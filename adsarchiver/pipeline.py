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
from .apify import Apify
from .config import Config
from .dedupe import collapse_versions, drop_existing
from .media import download_ad_media
from .models import ArchivedAd, RunSummary
from .normalize import normalize_items
from .notion import Notion, archive_properties, match_org, run_properties

log = logging.getLogger(__name__)
TZ = ZoneInfo("America/New_York")


def today_et() -> date:
    return datetime.now(TZ).date()


def resolve_input(cfg: Config, run_date: date) -> dict:
    inp = dict(cfg.apify_input)
    if inp.get("onlyAdsNewerThan") == "yesterday":
        inp["onlyAdsNewerThan"] = (run_date - timedelta(days=1)).isoformat()
    return inp


def actions_log_url() -> str | None:
    server, repo, run = (os.environ.get(k) for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    return f"{server}/{repo}/actions/runs/{run}" if server and repo and run else None


def run(cfg: Config, *, dry_run: bool, dataset_id: str | None = None, input_file: str | None = None,
        download_media: bool = True, out_dir: Path = Path("out"), run_date: date | None = None) -> RunSummary:
    run_date = run_date or today_et()
    summary = RunSummary(run_date=run_date, dry_run=dry_run, log_url=actions_log_url())
    work = out_dir / run_date.isoformat()
    work.mkdir(parents=True, exist_ok=True)

    notion_token = os.environ.get("NOTION_TOKEN")
    notion = Notion(notion_token) if notion_token else None
    if not dry_run and not notion:
        raise SystemExit("NOTION_TOKEN is not set")

    try:
        _run(cfg, summary, notion, dry_run=dry_run, dataset_id=dataset_id, input_file=input_file,
             download_media=download_media, work=work)
    except Exception as e:
        log.exception("Run failed")
        summary.status = "Failed"
        summary.errors.append(f"{type(e).__name__}: {e}"[:1500])
    finally:
        (work / "summary.json").write_text(json.dumps(summary.to_dict(), indent=2))
        if notion and not dry_run:
            try:
                notion.create_page(cfg.runs_ds, run_properties(summary))
            except Exception as e:
                log.error("Could not write the Ad Scan Runs row: %s", e)
    return summary


def _run(cfg: Config, s: RunSummary, notion: Notion | None, *, dry_run: bool, dataset_id: str | None,
         input_file: str | None, download_media: bool, work: Path) -> None:
    # 1. Get raw items
    if input_file:
        items = json.loads(Path(input_file).read_text())
    else:
        token = os.environ.get("APIFY_TOKEN")
        if not token:
            raise SystemExit("APIFY_TOKEN is not set")
        apify = Apify(token)
        if dataset_id:
            # Reprocessing old data starts no new run, so this job costs nothing.
            run_info = apify.dataset_run(dataset_id)
            s.apify_run_id = f"reprocessed {run_info['id'] if run_info else dataset_id}"
            s.apify_cost_usd = 0.0
        else:
            res = apify.run_and_wait(cfg.actor, resolve_input(cfg, s.run_date), cfg.max_total_charge_usd,
                                     cfg.poll_timeout_minutes)
            s.apify_run_id, s.apify_cost_usd, dataset_id = res.run_id, res.cost_usd, res.dataset_id
            if res.partial:
                s.status = "Partial"
                s.errors.append(f"Apify run ended {res.status}; using whatever it collected")
        items = apify.dataset_items(dataset_id)
    s.fetched = len(items)
    log.info("Fetched %d items", s.fetched)

    # 2. Normalize, filter, collapse
    ads = normalize_items(items)
    kept, dropped, s.unrecognized_pages = flt.apply_filters(ads, cfg.filters)
    s.dropped = len(dropped) + (len(items) - len(ads))
    reps, s.collapsed = collapse_versions(kept, cfg.collapse_duplicate_versions)
    s.kept = len(reps)

    # 3. Skip what's already archived
    if notion:
        ids, hashes = notion.existing_archive_keys(cfg.archive_ds)
        reps, s.already_archived = drop_existing(reps, ids, hashes)
    reps.sort(key=lambda a: (-len(a.tags), a.page_name.lower()))
    if len(reps) > cfg.max_ads_per_run:
        s.errors.append(f"{len(reps) - cfg.max_ads_per_run} ads over max_ads_per_run were not archived")
        reps = reps[:cfg.max_ads_per_run]

    by_url, by_name = notion.organizations_index(cfg.organizations_ds) if notion else ({}, {})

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
