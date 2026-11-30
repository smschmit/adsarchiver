from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Literal

Format = Literal["Video", "Image", "Carousel", "Text"]


@dataclass
class MediaRef:
    role: str          # "poster", "video", "image1", "image2", ...
    url: str


@dataclass
class Ad:
    ad_id: str
    page_id: str | None
    page_name: str
    page_url: str | None
    page_categories: list[str]
    headline: str | None
    body: str
    cta: str | None
    landing_url: str | None
    library_url: str
    started: date | None
    format: Format
    platforms: list[str]
    media: list[MediaRef]
    collation_id: str | None = None
    collation_count: int = 1
    source: str = "meta"                 # meta | google
    org_page_id: str | None = None       # Organizations row, when the source already knows it (Google)
    status: str = "Active"               # Status at Capture

    # Filled in later in the pipeline
    tags: list[str] = field(default_factory=list)
    creative_hash: str = ""
    other_versions: list[str] = field(default_factory=list)
    versions: int = 1
    notes: list[str] = field(default_factory=list)

    @property
    def all_ids(self) -> list[str]:
        return [self.ad_id, *self.other_versions]


@dataclass
class OrgRow:
    page_id: str
    name: str
    facebook_url: str | None
    competitor: bool = False
    notes: str = ""
    website: str | None = None


@dataclass
class UploadedFile:
    role: str
    filename: str
    content_type: str
    upload_id: str


@dataclass
class ArchivedAd:
    ad: Ad
    notion_url: str | None
    files: list[UploadedFile]


@dataclass
class PageCheck:
    """One account a page-based subset asked Apify about."""
    subset: str
    name: str
    url: str
    active_ads: int = 0          # items returned; equal to maxAds means "at least this many"
    cap: int | None = None


@dataclass
class RunSummary:
    run_date: date
    scan: str = ""
    subsets: list[str] = field(default_factory=list)
    page_checks: list[PageCheck] = field(default_factory=list)
    apify_notes: list[str] = field(default_factory=list)
    status: str = "Succeeded"            # Succeeded | Partial | Failed
    apify_run_id: str | None = None
    apify_cost_usd: float | None = None
    fetched: int = 0
    kept: int = 0
    dropped: int = 0
    collapsed: int = 0
    already_archived: int = 0
    archived: list[ArchivedAd] = field(default_factory=list)
    file_failures: list[str] = field(default_factory=list)
    unrecognized_pages: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    log_url: str | None = None
    dry_run: bool = False

    def to_dict(self) -> dict:
        return {
            "run_date": self.run_date.isoformat(),
            "scan": self.scan,
            "subsets": self.subsets,
            "pages_checked": [
                {"subset": c.subset, "name": c.name, "url": c.url, "active_ads": c.active_ads,
                 "at_cap": c.cap is not None and c.active_ads >= c.cap}
                for c in self.page_checks
            ],
            "apify_notes": self.apify_notes,
            "status": self.status,
            "dry_run": self.dry_run,
            "apify_run_id": self.apify_run_id,
            "apify_cost_usd": self.apify_cost_usd,
            "fetched": self.fetched,
            "kept": self.kept,
            "dropped": self.dropped,
            "collapsed": self.collapsed,
            "already_archived": self.already_archived,
            "archived_count": len(self.archived),
            "archived": [
                {
                    "ad_id": a.ad.ad_id,
                    "advertiser": a.ad.page_name,
                    "headline": a.ad.headline,
                    "format": a.ad.format,
                    "tags": a.ad.tags,
                    "versions": a.ad.versions,
                    "notion_url": a.notion_url,
                    "files": [f.filename for f in a.files],
                }
                for a in self.archived
            ],
            "file_failures": self.file_failures,
            "unrecognized_pages": self.unrecognized_pages,
            "errors": self.errors,
            "log_url": self.log_url,
        }
