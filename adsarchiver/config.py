from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml


def _compile(patterns: list[str]) -> list[re.Pattern]:
    return [re.compile(p, re.IGNORECASE) for p in patterns]


@dataclass
class FilterConfig:
    blocklist_pages: set[str]
    allowlist_pages: set[str]
    education_categories: set[str]
    excluded_categories: set[str]
    excluded_page_patterns: list[re.Pattern]
    excluded_text_patterns: list[re.Pattern]
    education_text_patterns: list[re.Pattern]
    tags: dict[str, list[re.Pattern]]


@dataclass
class Config:
    raw: dict
    actor: str
    max_total_charge_usd: float
    poll_timeout_minutes: int
    apify_input: dict
    max_ads_per_run: int
    max_file_mib: int
    collapse_duplicate_versions: bool
    archive_ds: str
    organizations_ds: str
    runs_ds: str
    filters: FilterConfig


def load_config(path: str | Path = "config.yaml") -> Config:
    raw = yaml.safe_load(Path(path).read_text())
    a, ar, n, f = raw["apify"], raw["archive"], raw["notion"], raw["filters"]
    def lower(xs):
        out = set()
        for x in xs or []:
            if not isinstance(x, str):
                raise ValueError(f"config.yaml: list entry {x!r} is not plain text. "
                                 "Put quotes around names that contain a colon.")
            out.add(x.strip().lower())
        return out
    filters = FilterConfig(
        blocklist_pages=lower(f.get("blocklist_pages")),
        allowlist_pages=lower(f.get("allowlist_pages")),
        education_categories=lower(f.get("education_categories")),
        excluded_categories=lower(f.get("excluded_categories")),
        excluded_page_patterns=_compile(f.get("excluded_page_patterns") or []),
        excluded_text_patterns=_compile(f.get("excluded_text_patterns") or []),
        education_text_patterns=_compile(f.get("education_text_patterns") or []),
        tags={name: _compile(pats) for name, pats in (raw.get("tags") or {}).items()},
    )
    cap = float(a["max_total_charge_usd"])
    if cap > 1.0:
        raise ValueError("apify.max_total_charge_usd above $1.00 looks like a typo; refusing to run")
    return Config(
        raw=raw,
        actor=a["actor"],
        max_total_charge_usd=cap,
        poll_timeout_minutes=int(a.get("poll_timeout_minutes", 20)),
        apify_input=dict(a["input"]),
        max_ads_per_run=int(ar.get("max_ads_per_run", 200)),
        max_file_mib=int(ar.get("max_file_mib", 200)),
        collapse_duplicate_versions=bool(ar.get("collapse_duplicate_versions", True)),
        archive_ds=n["archive_data_source_id"],
        organizations_ds=n["organizations_data_source_id"],
        runs_ds=n["runs_data_source_id"],
        filters=filters,
    )
