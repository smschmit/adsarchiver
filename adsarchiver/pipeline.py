from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from . import filters as flt
from .apify import GOOGLE_FIELDS, Apify
from .config import PAGES_PER_RUN, Config, Scan, Subset
from .dedupe import collapse_versions, drop_existing
from .google import domain_of_item, is_google_items, normalize_google_items
from .media import download_ad_media
from .models import Ad, ArchivedAd, OrgRow, PageCheck, RunSummary
from .normalize import normalize_items
from .notion import (Notion, archive_properties, match_org, norm_fb_url, norm_name, organizations_index,
                     run_children, run_properties, select_google_organizations, select_organizations)

log = logging.getLogger(__name__)
TZ = ZoneInfo("America/New_York")


def today_et() -> date:
    return datetime.now(TZ).date()


def resolve_input(sub: Subset, run_date: date) -> dict:
    inp = dict(sub.input)
    if inp.get("onlyAdsNewerThan") == "yesterday":
        inp["onlyAdsNewerThan"] = (run_date - timedelta(days=1)).isoformat()
    return inp


def actions_log_url() -> str | None:
    server, repo, run = (os.environ.get(k) for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    return f"{server}/{repo}/actions/runs/{run}" if server and repo and run else None


def run(cfg: Config, scan: Scan, *, dry_run: bool, dataset_id: str | None = None, input_file: str | None = None,
        download_media: bool = True, out_dir: Path = Path("out"), run_date: date | None = None) -> RunSummary:
    run_date = run_date or today_et()
    summary = RunSummary(run_date=run_date, scan=scan.name, subsets=list(scan.check), dry_run=dry_run,
                         log_url=actions_log_url())
    work = out_dir / run_date.isoformat()
    work.mkdir(parents=True, exist_ok=True)

    notion_token = os.environ.get("NOTION_TOKEN")
    notion = Notion(notion_token) if notion_token else None
    if not dry_run and not notion:
        raise SystemExit("NOTION_TOKEN is not set")

    try:
        _run(cfg, scan, summary, notion, dry_run=dry_run, dataset_id=dataset_id, input_file=input_file,
             download_media=download_media, work=work)
    except Exception as e:
        log.exception("Run failed")
        summary.status = "Failed"
        summary.errors.append(f"{type(e).__name__}: {e}"[:1500])
    finally:
        (work / "summary.json").write_text(json.dumps(summary.to_dict(), indent=2))
        if notion and not dry_run:
            try:
                notion.create_page(cfg.runs_ds, run_properties(summary), run_children(summary))
            except Exception as e:
                log.error("Could not write the Ad Scan Runs row: %s", e)
    return summary


def subset_pages(sub: Subset, orgs: list[OrgRow]) -> list[tuple[str, str]]:
    """(display name, Facebook URL) for each page a page-based subset checks."""
    if sub.kind == "pages":
        out, seen = [], set()
        for url in sub.pages:
            key = norm_fb_url(url)
            if key and key not in seen:
                seen.add(key)
                out.append((key.removeprefix("id:"), url))
        return out
    rows = select_organizations(orgs, competitor=sub.competitor, notes_contains=sub.notes_contains,
                                names=sub.names)
    return [(r.name, r.facebook_url) for r in rows]


def count_page_ads(items: list[dict], sub: Subset, pages: list[tuple[str, str]]) -> list[PageCheck]:
    cap = sub.input.get("maxAds")
    checks = {norm_fb_url(url): PageCheck(sub.name, name, url, 0, cap) for name, url in pages}
    by_name = {norm_name(c.name): c for c in checks.values()}
    seen: set[str] = set()
    for it in items:
        ad_id = str(it.get("adArchiveId") or "")
        if not ad_id or ad_id in seen:
            continue
        seen.add(ad_id)
        c = (checks.get(norm_fb_url(it.get("pageUrl")))
             or checks.get(f"id:{it.get('pageId')}")
             or by_name.get(norm_name(it.get("pageName"))))
        if c:
            c.active_ads += 1
    return list(checks.values())


def google_domains(sub: Subset, orgs: list[OrgRow]) -> list[tuple[OrgRow, str]]:
    return select_google_organizations(orgs, competitor=sub.competitor, notes_contains=sub.notes_contains,
                                       names=sub.names)


def google_org_index(orgs: list[OrgRow]) -> dict[str, tuple[str, str]]:
    """Site domain -> (Organizations page id, name), for every row with a Website."""
    return {dom: (r.page_id, r.name) for r, dom in
            select_google_organizations(orgs, competitor=None, notes_contains=[], names=[])}


def count_google_ads(items: list[dict], sub: Subset, domains: list[tuple[OrgRow, str]]) -> list[PageCheck]:
    cap = sub.input.get("resultsLimit")
    checks = {dom: PageCheck(sub.name, r.name, dom, 0, cap) for r, dom in domains}
    seen: set[str] = set()
    for it in items:
        cid = it.get("creativeId")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        dom = domain_of_item(it)
        if dom in checks:
            checks[dom].active_ads += 1
    return list(checks.values())


def _fetch_google(apify: Apify, cfg: Config, sub: Subset, s: RunSummary, orgs: list[OrgRow],
                  budget_left: float) -> tuple[list[dict], float]:
    domains = google_domains(sub, orgs)
    if not domains:
        s.errors.append(f"{sub.name}: no Organizations rows with a Website matched; nothing checked")
        return [], 0.0
    if budget_left + 1e-9 < sub.max_charge_usd:
        s.status = "Partial"
        s.errors.append(f"{sub.name}: scan budget left (${budget_left:.2f}) is below this subset's cap; skipped")
        return [], 0.0
    inp = {**sub.input, "domains": [d for _, d in domains],
           "startDate": (s.run_date - timedelta(days=sub.lookback_days)).isoformat(),
           "endDate": s.run_date.isoformat()}
    res = apify.run_and_wait(sub.actor or cfg.actor, inp, sub.max_charge_usd,
                             sub.poll_timeout_minutes or cfg.poll_timeout_minutes)
    s.apify_run_id = ", ".join(x for x in (s.apify_run_id, res.run_id) if x)
    if res.cost_usd is not None:
        s.apify_cost_usd = (s.apify_cost_usd or 0.0) + res.cost_usd
    if res.status_message:
        s.apify_notes.append(f"{sub.name}: {res.status_message}"[:500])
    if res.partial:
        s.status = "Partial"
        s.errors.append(f"{sub.name}: Apify run ended {res.status}; using whatever it collected")
    items = apify.dataset_items(res.dataset_id, fields=GOOGLE_FIELDS)
    s.page_checks.extend(count_google_ads(items, sub, domains))
    return items, sub.max_charge_usd


def _fetch_subset(apify: Apify, cfg: Config, sub: Subset, s: RunSummary, orgs: list[OrgRow],
                  budget_left: float) -> tuple[list[dict], float]:
    """Start this subset's Apify run(s) (each once, never retried) and return items and spend cap used."""
    if sub.kind == "google_organizations":
        return _fetch_google(apify, cfg, sub, s, orgs, budget_left)
    if sub.kind == "keywords":
        batches = [resolve_input(sub, s.run_date)]
        pages: list[tuple[str, str]] = []
    else:
        pages = subset_pages(sub, orgs)
        if not pages:
            s.errors.append(f"{sub.name}: no Facebook pages matched; nothing checked")
            return [], 0.0
        batches = [{**sub.input, "pageUrls": [u for _, u in pages[i:i + PAGES_PER_RUN]]}
                   for i in range(0, len(pages), PAGES_PER_RUN)]
    affordable = int(round(budget_left / sub.max_charge_usd, 6))
    if affordable < len(batches):
        s.status = "Partial"
        s.errors.append(f"{sub.name}: needs {len(batches)} Apify runs but the scan budget covers "
                        f"{affordable}; skipped the rest")
        batches = batches[:affordable]
    items: list[dict] = []
    for i, inp in enumerate(batches, 1):
        res = apify.run_and_wait(cfg.actor, inp, sub.max_charge_usd, cfg.poll_timeout_minutes)
        label = f"{sub.name} run {i}/{len(batches)}" if len(batches) > 1 else sub.name
        s.apify_run_id = ", ".join(x for x in (s.apify_run_id, res.run_id) if x)
        if res.cost_usd is not None:
            s.apify_cost_usd = (s.apify_cost_usd or 0.0) + res.cost_usd
        if res.status_message:
            s.apify_notes.append(f"{label}: {res.status_message}"[:500])
        if res.partial:
            s.status = "Partial"
            s.errors.append(f"{label}: Apify run ended {res.status}; using whatever it collected")
        items.extend(apify.dataset_items(res.dataset_id))
    if pages:
        s.page_checks.extend(count_page_ads(items, sub, pages))
    return items, sub.max_charge_usd * len(batches)


def _filter(ads: list[Ad], sub: Subset, cfg: Config, s: RunSummary) -> list[Ad]:
    if sub.education_filter:
        kept, dropped, unrecognized = flt.apply_filters(ads, cfg.filters)
        s.unrecognized_pages.extend(n for n in unrecognized if n not in s.unrecognized_pages)
    else:
        kept, dropped = flt.apply_blocklist(ads, cfg.filters)
    s.dropped += len(dropped)
    return kept


def _run(cfg: Config, scan: Scan, s: RunSummary, notion: Notion | None, *, dry_run: bool,
         dataset_id: str | None, input_file: str | None, download_media: bool, work: Path) -> None:
    subsets = [cfg.subsets[c] for c in scan.check]
    orgs = notion.organizations(cfg.organizations_ds) if notion else []

    # 1. Get raw items, per subset
    per_subset: list[tuple[Subset, list[dict]]] = []
    if input_file or dataset_id:
        # Reprocessing saved data starts no new run.
        if input_file:
            items = json.loads(Path(input_file).read_text())
        else:
            apify = _apify()
            run_info = apify.dataset_run(dataset_id)
            s.apify_run_id = f"reprocessed {run_info['id'] if run_info else dataset_id}"
            s.apify_cost_usd = 0.0
            items = apify.dataset_items(dataset_id, fields=None)
        # A saved dataset is processed by the scan's first subset of the matching source.
        google_subs = [x for x in subsets if x.kind == "google_organizations"]
        if is_google_items(items):
            if not google_subs:
                raise ValueError("This dataset holds Google ads; pick a scan that checks a google_organizations subset")
            per_subset.append((google_subs[0], items))
        else:
            per_subset.append((next((x for x in subsets if x.kind != "google_organizations"), subsets[0]), items))
    else:
        apify = _apify()
        budget = cfg.max_charge_per_scan_usd
        for sub in subsets:
            items, used = _fetch_subset(apify, cfg, sub, s, orgs, budget)
            budget -= used
            per_subset.append((sub, items))

    # 2. Normalize and filter each subset by its own rules, then merge
    kept_by_id: dict[str, Ad] = {}
    google_index = google_org_index(orgs)
    for sub, items in per_subset:
        s.fetched += len(items)
        if sub.kind == "google_organizations":
            ads = normalize_google_items(items, google_index, s.run_date)
        else:
            ads = normalize_items(items)
        s.dropped += len(items) - len(ads)
        for ad in _filter(ads, sub, cfg, s):
            kept_by_id.setdefault(ad.ad_id, ad)
    log.info("Fetched %d items", s.fetched)
    # Google creatives already carry their own variations, so only Meta ads are collapsed.
    meta = [a for a in kept_by_id.values() if a.source != "google"]
    google = [a for a in kept_by_id.values() if a.source == "google"]
    reps, s.collapsed = collapse_versions(meta, cfg.collapse_duplicate_versions)
    reps += google
    s.kept = len(reps)

    # 3. Skip what's already archived
    if notion:
        ids, hashes = notion.existing_archive_keys(cfg.archive_ds)
        reps, s.already_archived = drop_existing(reps, ids, hashes)
    reps.sort(key=lambda a: (-len(a.tags), a.page_name.lower()))
    if len(reps) > cfg.max_ads_per_run:
        s.errors.append(f"{len(reps) - cfg.max_ads_per_run} ads over max_ads_per_run were not archived "
                        "(the next scan picks them up)")
        reps = reps[:cfg.max_ads_per_run]

    by_url, by_name = organizations_index(orgs)

    # 4-6. Per ad: download, upload, create row
    dl = requests.Session()
    dl.headers["User-Agent"] = "Mozilla/5.0 (adsarchiver)"
    max_bytes = cfg.max_file_mib * 1024 * 1024
    for ad in reps:
        ad_dir = work / "media" / ad.ad_id
        files, failures = (download_ad_media(ad, ad_dir, dl, max_bytes) if download_media else ([], []))
        s.file_failures.extend(f"{ad.page_name} {ad.ad_id} {f}" for f in failures)
        org = match_org(ad, by_url, by_name)
        if dry_run:
            s.archived.append(ArchivedAd(ad, None, []))
            continue
        try:
            uploads = []
            for f in files:
                try:
                    uploads.append(notion.upload_file(f))
                except Exception as e:
                    failures.append(f"{f.role}: upload failed")
                    s.file_failures.append(f"{ad.page_name} {ad.ad_id} {f.role}: upload failed ({e})"[:300])
            page = notion.create_page(cfg.archive_ds, archive_properties(ad, uploads, org, s.run_date, failures))
            s.archived.append(ArchivedAd(ad, page.get("url"), uploads))
            log.info("Archived %s %s (%d files)", ad.page_name, ad.ad_id, len(uploads))
        except Exception as e:
            s.status = "Partial"
            s.errors.append(f"{ad.page_name} {ad.ad_id}: {e}"[:500])
            log.error("Failed to archive %s: %s", ad.ad_id, e)
        finally:
            shutil.rmtree(ad_dir, ignore_errors=True)


def _apify() -> Apify:
    token = os.environ.get("APIFY_TOKEN")
    if not token:
        raise SystemExit("APIFY_TOKEN is not set")
    return Apify(token)
