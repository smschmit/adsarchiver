"""Notion REST client: file uploads, archive rows, Organizations lookup, run log.

This client only ever creates pages and file uploads. It has no update or delete calls.
"""
from __future__ import annotations

import logging
import math
import re
from datetime import date
from urllib.parse import parse_qs, urlparse

import requests

from .http import RateLimiter, request
from .media import LocalFile
from .google import site_domain
from .models import Ad, OrgRow, RunSummary, UploadedFile

log = logging.getLogger(__name__)

API = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"
SINGLE_PART_MAX = 20 * 1024 * 1024
PART_SIZE = 10 * 1024 * 1024
RICH_TEXT_CHUNK = 2000
RICH_TEXT_MAX_OBJECTS = 100
_ad_id_re = re.compile(r"\b\d{12,20}\b")


# ---------- payload helpers (pure, unit-tested) ----------

def _text_chunks(s: str, limit: int) -> list[str]:
    """Split s into chunks of at most `limit` UTF-16 code units (Notion's length measure), never splitting a character."""
    chunks: list[str] = []
    start = units = 0
    for i, ch in enumerate(s):
        w = 2 if ord(ch) > 0xFFFF else 1
        if units + w > limit:
            chunks.append(s[start:i])
            start, units = i, 0
        units += w
    if start < len(s):
        chunks.append(s[start:])
    return chunks


def rich_text(s: str | None) -> list[dict]:
    if not s:
        return []
    chunks = _text_chunks(s, RICH_TEXT_CHUNK)[:RICH_TEXT_MAX_OBJECTS]
    return [{"type": "text", "text": {"content": c}} for c in chunks]


def plain_text(prop: dict | None) -> str:
    if not prop:
        return ""
    items = prop.get("rich_text") or prop.get("title") or []
    return "".join(i.get("plain_text") or i.get("text", {}).get("content", "") for i in items)


def short_name(page_name: str) -> str:
    s = re.sub(r"\s*[|\-–—:]\s.*$", "", page_name).strip()   # "Acme Tutoring - Boston" -> "Acme Tutoring"
    return s or page_name.strip()


def ad_title(ad: Ad) -> str:
    gist = ad.headline or " ".join(ad.body.split()[:6]) or ad.format
    return f"{short_name(ad.page_name)}: {gist}"[:100]


def norm_fb_url(url: str | None) -> str | None:
    if not url:
        return None
    u = urlparse(url if "://" in url else f"https://{url}")
    host = u.netloc.lower().removeprefix("www.").removeprefix("m.").removeprefix("web.")
    if "facebook.com" not in host and "fb.com" not in host:
        return None
    if u.path.rstrip("/") == "/profile.php":
        pid = parse_qs(u.query).get("id", [None])[0]
        return f"id:{pid}" if pid else None
    segs = [s for s in u.path.lower().split("/") if s]
    if not segs:
        return None
    if segs[0] in ("pages", "people") and len(segs) >= 3 and segs[2].isdigit():
        return f"id:{segs[2]}"
    first = segs[0]
    return f"id:{first}" if first.isdigit() else first


def norm_name(name: str | None) -> str:
    s = (name or "").lower()
    s = re.sub(r"\b(llc|inc|co|corp|the)\b\.?", " ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def notes_text(ad: Ad, linked: bool, file_failures: list[str]) -> str:
    parts = []
    if not linked:
        parts.append(ad.page_name)
    parts.append("Auto-archived by adsarchiver")
    if ad.other_versions:
        parts.append(f"Also running as {len(ad.other_versions)} other version(s): {', '.join(ad.other_versions)}")
    if file_failures:
        parts.append("Media issues: " + "; ".join(file_failures))
    parts.extend(ad.notes)
    return " · ".join(parts)


def archive_properties(ad: Ad, files: list[UploadedFile], org_page_id: str | None,
                       captured: date, file_failures: list[str]) -> dict:
    props: dict = {
        "Ad": {"title": rich_text(ad_title(ad))},
        "Format": {"select": {"name": ad.format}},
        "Media": {"files": [{"type": "file_upload", "file_upload": {"id": f.upload_id}, "name": f.filename}
                            for f in files]},
        "Headline": {"rich_text": rich_text(ad.headline)},
        "Body Text": {"rich_text": rich_text(ad.body)},
        "CTA": {"rich_text": rich_text(ad.cta)},
        "Landing URL": {"url": ad.landing_url},
        "Ad Library URL": {"url": ad.library_url},
        "Ad ID": {"rich_text": rich_text(ad.ad_id)},
        "Platforms": {"multi_select": [{"name": p} for p in ad.platforms]},
        "Status at Capture": {"select": {"name": ad.status}},
        "Captured": {"date": {"start": captured.isoformat()}},
        "Notes": {"rich_text": rich_text(notes_text(ad, bool(org_page_id), file_failures))},
        "Tags": {"multi_select": [{"name": t} for t in ad.tags]},
        "Versions": {"number": ad.versions},
        "Source": {"select": {"name": "Auto"}},
        "Creative Hash": {"rich_text": rich_text(ad.creative_hash)},
    }
    if ad.started:
        props["Started"] = {"date": {"start": ad.started.isoformat()}}
    if org_page_id:
        props["Advertiser"] = {"relation": [{"id": org_page_id}]}
    return props


def run_title(run_date, scan: str | None, dry_run: bool = False) -> str:
    return f"{run_date.isoformat()} {scan or 'scan'}" + (" (dry run)" if dry_run else "")


def run_properties(s: RunSummary) -> dict:
    lines = [f"{a.ad.page_name}: {a.ad.headline or ad_title(a.ad)}" + (f" ({a.notion_url})" if a.notion_url else "")
             for a in s.archived]
    title = run_title(s.run_date, s.scan, s.dry_run)
    props = {
        "Run": {"title": rich_text(title)},
        "Run Date": {"date": {"start": s.run_date.isoformat()}},
        "Status": {"select": {"name": s.status}},
        "Apify Run ID": {"rich_text": rich_text(s.apify_run_id)},
        "Apify Cost": {"number": round(s.apify_cost_usd, 4) if s.apify_cost_usd is not None else None},
        "Ads Fetched": {"number": s.fetched},
        "Kept": {"number": s.kept},
        "Dropped": {"number": s.dropped},
        "Collapsed": {"number": s.collapsed},
        "Already Archived": {"number": s.already_archived},
        "Archived": {"number": len(s.archived)},
        "File Failures": {"number": len(s.file_failures)},
        "Archived Ads": {"rich_text": rich_text("\n".join(lines))},
        "Unrecognized Pages": {"rich_text": rich_text(", ".join(s.unrecognized_pages))},
        "Errors": {"rich_text": rich_text("\n".join(s.errors))},
    }
    if s.log_url:
        props["Log URL"] = {"url": s.log_url}
    return props


def _para(text: str) -> dict:
    return {"object": "block", "type": "paragraph", "paragraph": {"rich_text": rich_text(text)}}


def _bullet(text: str) -> dict:
    return {"object": "block", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": rich_text(text)}}


def _heading(text: str) -> dict:
    return {"object": "block", "type": "heading_2", "heading_2": {"rich_text": rich_text(text)}}


def run_children(s: RunSummary) -> list[dict]:
    """Page body for the Ad Scan Runs row: which accounts were checked and how many ads each had."""
    blocks = [_para(f"Scan: {s.scan or 'scan'}. Subsets: {', '.join(s.subsets) or 'n/a'}.")]
    by_subset: dict[str, list] = {}
    for c in s.page_checks:
        by_subset.setdefault(c.subset, []).append(c)
    for subset, checks in by_subset.items():
        running = sum(1 for c in checks if c.active_ads)
        blocks.append(_heading(f"Pages checked: {subset} ({running} of {len(checks)} running ads)"))
        for c in sorted(checks, key=lambda c: (-c.active_ads, c.name.lower())):
            n = f"{c.active_ads}+" if c.cap is not None and c.active_ads >= c.cap else str(c.active_ads)
            blocks.append(_bullet(f"{c.name}: {n} active ads" if c.active_ads else f"{c.name}: none"))
    if s.apify_notes:
        blocks.append(_heading("Apify notes"))
        blocks.extend(_bullet(n) for n in s.apify_notes)
    return blocks[:100]   # Notion's per-request block limit


# ---------- client ----------

class Notion:
    def __init__(self, token: str, session: requests.Session | None = None, per_second: float = 3.0):
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION})
        self.limiter = RateLimiter(per_second)

    def _req(self, method: str, path: str, **kw) -> dict:
        r = request(self.s, method, f"{API}{path}", limiter=self.limiter, **kw)
        return r.json()

    # --- reads ---

    def property_ids(self, data_source_id: str, names: list[str]) -> list[str]:
        ds = self._req("GET", f"/data_sources/{data_source_id}")
        props = ds.get("properties", {})
        missing = [n for n in names if n not in props]
        if missing:
            raise RuntimeError(f"Notion data source {data_source_id} is missing properties {missing}")
        return [props[n]["id"] for n in names]

    def query_all(self, data_source_id: str, prop_names: list[str], filter_: dict | None = None):
        ids = self.property_ids(data_source_id, prop_names)
        params = [("filter_properties[]", i) for i in ids]
        body: dict = {"page_size": 100}
        if filter_:
            body["filter"] = filter_
        while True:
            res = self._req("POST", f"/data_sources/{data_source_id}/query", params=params, json=body)
            yield from res.get("results", [])
            if not res.get("has_more"):
                return
            body["start_cursor"] = res["next_cursor"]

    def existing_archive_keys(self, archive_ds: str) -> tuple[set[str], set[str]]:
        ids, hashes = set(), set()
        for page in self.query_all(archive_ds, ["Ad ID", "Creative Hash", "Notes"]):
            p = page.get("properties", {})
            ad_id = plain_text(p.get("Ad ID")).strip()
            if ad_id:
                ids.add(ad_id)
            h = plain_text(p.get("Creative Hash")).strip()
            if h:
                hashes.add(h)
            ids.update(_ad_id_re.findall(plain_text(p.get("Notes"))))
        return ids, hashes

    def run_exists(self, runs_ds: str, title: str) -> bool:
        """True if Ad Scan Runs already has a row with this exact title (any status)."""
        rows = self.query_all(runs_ds, ["Run"], {"property": "Run", "title": {"equals": title}})
        return next(iter(rows), None) is not None

    def organizations(self, org_ds: str) -> list[OrgRow]:
        rows = []
        for page in self.query_all(org_ds, ["Name", "Facebook URL", "Competitor", "Notes", "Website"]):
            p = page.get("properties", {})
            rows.append(OrgRow(
                page_id=page["id"],
                name=plain_text(p.get("Name")).strip(),
                facebook_url=((p.get("Facebook URL") or {}).get("url") or "").strip() or None,
                competitor=bool((p.get("Competitor") or {}).get("checkbox")),
                notes=plain_text(p.get("Notes")),
                website=((p.get("Website") or {}).get("url") or "").strip() or None,
            ))
        return rows

    # --- writes (create only) ---

    def upload_file(self, f: LocalFile) -> UploadedFile:
        if f.size <= SINGLE_PART_MAX:
            fu = self._req("POST", "/file_uploads", json={
                "mode": "single_part", "filename": f.filename, "content_type": f.content_type})
            with f.path.open("rb") as fh:
                self._req("POST", f"/file_uploads/{fu['id']}/send",
                          files={"file": (f.filename, fh, f.content_type)}, timeout=300)
        else:
            parts = math.ceil(f.size / PART_SIZE)
            fu = self._req("POST", "/file_uploads", json={
                "mode": "multi_part", "number_of_parts": parts,
                "filename": f.filename, "content_type": f.content_type})
            with f.path.open("rb") as fh:
                for n in range(1, parts + 1):
                    chunk = fh.read(PART_SIZE)
                    self._req("POST", f"/file_uploads/{fu['id']}/send",
                              data={"part_number": str(n)},
                              files={"file": (f.filename, chunk, f.content_type)}, timeout=300)
            self._req("POST", f"/file_uploads/{fu['id']}/complete", json={})
        return UploadedFile(f.role, f.filename, f.content_type, fu["id"])

    def create_page(self, data_source_id: str, properties: dict, children: list[dict] | None = None) -> dict:
        body = {"parent": {"type": "data_source_id", "data_source_id": data_source_id}, "properties": properties}
        if children:
            body["children"] = children
        return self._req("POST", "/pages", json=body)


def organizations_index(rows: list[OrgRow]) -> tuple[dict[str, str], dict[str, str]]:
    """Returns (normalized Facebook URL -> page id, normalized name -> page id)."""
    by_url, by_name = {}, {}
    for r in rows:
        key = norm_fb_url(r.facebook_url)
        if key:
            by_url.setdefault(key, r.page_id)
        name = norm_name(r.name)
        if name:
            by_name.setdefault(name, r.page_id)
    return by_url, by_name


def select_organizations(rows: list[OrgRow], *, competitor: bool | None, notes_contains: list[str],
                         names: list[str]) -> list[OrgRow]:
    """Rows for an organizations subset. Rows without a usable Facebook URL are skipped."""
    wanted = {norm_name(n) for n in names}
    out, seen = [], set()
    for r in sorted(rows, key=lambda r: r.name.lower()):
        key = norm_fb_url(r.facebook_url)
        if not key or key in seen:
            continue
        if competitor is not None and r.competitor != competitor:
            continue
        if any(n.lower() not in r.notes.lower() for n in notes_contains):
            continue
        if wanted and norm_name(r.name) not in wanted:
            continue
        seen.add(key)
        out.append(r)
    return out


def select_google_organizations(rows: list[OrgRow], *, competitor: bool | None, notes_contains: list[str],
                                names: list[str]) -> list[tuple[OrgRow, str]]:
    """(row, site domain) for a google_organizations subset. Rows without a Website are skipped."""
    wanted = {norm_name(n) for n in names}
    out, seen = [], set()
    for r in sorted(rows, key=lambda r: r.name.lower()):
        dom = site_domain(r.website)
        if not dom or dom in seen:
            continue
        if competitor is not None and r.competitor != competitor:
            continue
        if any(n.lower() not in r.notes.lower() for n in notes_contains):
            continue
        if wanted and norm_name(r.name) not in wanted:
            continue
        seen.add(dom)
        out.append((r, dom))
    return out


def match_org(ad: Ad, by_url: dict[str, str], by_name: dict[str, str]) -> str | None:
    if ad.org_page_id:
        return ad.org_page_id
    for candidate in (norm_fb_url(ad.page_url), f"id:{ad.page_id}" if ad.page_id else None):
        if candidate and candidate in by_url:
            return by_url[candidate]
    return by_name.get(norm_name(ad.page_name)) or by_name.get(norm_name(short_name(ad.page_name)))
