"""Apify REST client: capped runs, each started exactly once, then read the dataset."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import requests

from .http import request

log = logging.getLogger(__name__)

API = "https://api.apify.com/v2"
FIELDS = ",".join([
    "adArchiveId", "adLibraryUrl", "pageId", "pageName", "pageUrl", "pageCategories", "pageLikeCount",
    "startDate", "title", "bodyText", "linkUrl", "ctaText", "displayFormat", "collationId",
    "collationCount", "platforms", "videoUrls", "videoPreviewUrls", "imageUrls",
])
GOOGLE_FIELDS = ",".join([
    "creativeId", "advertiserId", "advertiserName", "adLibraryUrl", "format", "firstShown", "lastShown",
    "previewUrl", "startUrl", "variations",
])
TERMINAL = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}


@dataclass
class RunResult:
    run_id: str
    status: str
    dataset_id: str
    cost_usd: float | None
    partial: bool
    status_message: str | None = None


class Apify:
    def __init__(self, token: str, session: requests.Session | None = None):
        self.s = session or requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"

    def start_run(self, actor: str, run_input: dict, max_charge_usd: float) -> dict:
        r = request(self.s, "POST", f"{API}/acts/{actor}/runs",
                    params={"maxTotalChargeUsd": f"{max_charge_usd:.2f}"}, json=run_input, attempts=1)
        return r.json()["data"]

    def get_run(self, run_id: str, wait_secs: int = 60) -> dict:
        r = request(self.s, "GET", f"{API}/actor-runs/{run_id}", params={"waitForFinish": wait_secs},
                    timeout=wait_secs + 30)
        return r.json()["data"]

    def run_and_wait(self, actor: str, run_input: dict, max_charge_usd: float, timeout_min: int) -> RunResult:
        # Start exactly once. Never retried: a retry could double the spend.
        run = self.start_run(actor, run_input, max_charge_usd)
        run_id = run["id"]
        log.info("Apify run %s started", run_id)
        deadline = time.monotonic() + timeout_min * 60
        while run["status"] not in TERMINAL and time.monotonic() < deadline:
            run = self.get_run(run_id)
            log.info("Apify run %s: %s", run_id, run["status"])
        status = run["status"]
        if status not in TERMINAL:
            log.warning("Apify run %s still %s after %d min; using partial data", run_id, status, timeout_min)
        return RunResult(
            run_id=run_id,
            status=status,
            dataset_id=run["defaultDatasetId"],
            cost_usd=run.get("usageTotalUsd"),
            partial=status != "SUCCEEDED",
            status_message=run.get("statusMessage"),
        )

    def dataset_items(self, dataset_id: str, page_size: int = 250, fields: str | None = FIELDS) -> list[dict]:
        items, offset = [], 0
        while True:
            params = {"clean": 1, "format": "json", "limit": page_size, "offset": offset}
            if fields:
                params["fields"] = fields
            r = request(self.s, "GET", f"{API}/datasets/{dataset_id}/items", params=params)
            page = r.json()
            items.extend(page)
            if len(page) < page_size:
                return items
            offset += page_size

    def dataset_run(self, dataset_id: str) -> dict | None:
        """Find the run that produced a dataset (for cost in backfill mode)."""
        try:
            r = request(self.s, "GET", f"{API}/datasets/{dataset_id}")
            run_id = r.json()["data"].get("actRunId")
            return self.get_run(run_id, wait_secs=0) if run_id else None
        except Exception as e:  # cost is nice-to-have in backfill
            log.warning("Could not look up run for dataset %s: %s", dataset_id, e)
            return None
