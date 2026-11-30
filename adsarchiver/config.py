from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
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


KINDS = ("keywords", "organizations", "pages", "google_organizations")
MAX_RUN_CAP = 1.00       # per Apify run
MAX_SCAN_CAP = 2.00      # all runs in one scan
PAGES_PER_RUN = 20       # actor limit for pageUrls


@dataclass
class Subset:
    name: str
    kind: str                         # keywords | organizations | pages | google_organizations
    max_charge_usd: float
    input: dict
    competitor: bool | None = None    # organizations / google_organizations only
    notes_contains: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    pages: list[str] = field(default_factory=list)
    actor: str | None = None          # overrides apify.actor (Google subsets use a different actor)
    lookback_days: int = 7            # google_organizations: ads shown in the last N days
    poll_timeout_minutes: int | None = None

    @property
    def education_filter(self) -> bool:
        """Keyword results need the education filter; chosen accounts only get the blocklist."""
        return self.kind == "keywords"


@dataclass
class Scan:
    name: str
    when: str | None
    check: list[str]
    until: date | None = None


@dataclass
class Config:
    raw: dict
    actor: str
    poll_timeout_minutes: int
    max_charge_per_scan_usd: float
    subsets: dict[str, Subset]
    scans: list[Scan]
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
    scan_cap = float(a.get("max_charge_per_scan_usd", 1.50))
    if scan_cap > MAX_SCAN_CAP:
        raise ValueError(f"apify.max_charge_per_scan_usd above ${MAX_SCAN_CAP:.2f} looks like a typo; refusing to run")
    subsets = {name: _subset(name, d) for name, d in (raw.get("subsets") or {}).items()}
    scans = [_scan(d, subsets) for d in raw.get("scans") or []]
    if not scans:
        raise ValueError("config.yaml: no scans defined")
    names = [x.name for x in scans]
    if len(set(names)) != len(names):
        raise ValueError("config.yaml: two scans share a name")
    whens = [x.when for x in scans if x.when]
    if len(set(whens)) != len(whens):
        raise ValueError("config.yaml: two scans share a 'when'; put both subsets in one scan's check list")
    for sc in scans:
        fixed = sum(subsets[c].max_charge_usd * (_runs(subsets[c]) or 1) for c in sc.check)
        if fixed > scan_cap:
            raise ValueError(f"scan {sc.name!r} could cost up to ${fixed:.2f}, over max_charge_per_scan_usd")
    return Config(
        raw=raw,
        actor=a["actor"],
        poll_timeout_minutes=int(a.get("poll_timeout_minutes", 20)),
        max_charge_per_scan_usd=scan_cap,
        subsets=subsets,
        scans=scans,
        max_ads_per_run=int(ar.get("max_ads_per_run", 200)),
        max_file_mib=int(ar.get("max_file_mib", 200)),
        collapse_duplicate_versions=bool(ar.get("collapse_duplicate_versions", True)),
        archive_ds=n["archive_data_source_id"],
        organizations_ds=n["organizations_data_source_id"],
        runs_ds=n["runs_data_source_id"],
        filters=filters,
    )


def _runs(sub: Subset) -> int | None:
    """Apify runs a subset needs, when known without asking Notion."""
    if sub.kind in ("keywords", "google_organizations"):
        return 1      # the Google actor takes every domain in one run
    if sub.kind == "pages":
        return -(-len(sub.pages) // PAGES_PER_RUN)
    return None


def _subset(name: str, d: dict) -> Subset:
    kind = d.get("kind")
    if kind not in KINDS:
        raise ValueError(f"subset {name!r}: kind must be one of {', '.join(KINDS)}")
    cap = float(d.get("max_charge_usd", 0))
    if not 0 < cap <= MAX_RUN_CAP:
        raise ValueError(f"subset {name!r}: max_charge_usd must be above 0 and at most ${MAX_RUN_CAP:.2f}")
    sub = Subset(
        name=name, kind=kind, max_charge_usd=cap, input=dict(d.get("input") or {}),
        competitor=d.get("competitor"),
        notes_contains=[str(x) for x in d.get("notes_contains") or []],
        names=[str(x) for x in d.get("names") or []],
        pages=[str(x) for x in d.get("pages") or []],
        actor=d.get("actor"),
        lookback_days=int(d.get("lookback_days", 7)),
        poll_timeout_minutes=int(d["poll_timeout_minutes"]) if d.get("poll_timeout_minutes") else None,
    )
    if kind == "keywords" and not sub.input.get("searchQueries"):
        raise ValueError(f"subset {name!r}: keywords subsets need input.searchQueries")
    if kind == "pages" and not sub.pages:
        raise ValueError(f"subset {name!r}: pages subsets need a pages list")
    if kind != "keywords" and "searchQueries" in sub.input:
        raise ValueError(f"subset {name!r}: searchQueries only belongs in keywords subsets")
    if kind == "google_organizations":
        if not sub.actor:
            raise ValueError(f"subset {name!r}: google_organizations subsets need an actor")
        if not 1 <= sub.lookback_days <= 31:
            raise ValueError(f"subset {name!r}: lookback_days must be 1-31")
        if not isinstance(sub.input.get("resultsLimit"), int) or sub.input["resultsLimit"] < 1:
            raise ValueError(f"subset {name!r}: set input.resultsLimit (ads per domain) so a run can't grow unbounded")
    return sub


def _scan(d: dict, subsets: dict[str, Subset]) -> Scan:
    name = str(d.get("name") or "").strip()
    if not name:
        raise ValueError("config.yaml: every scan needs a name")
    check = d.get("check") or []
    if isinstance(check, str):
        check = [check]
    if not check:
        raise ValueError(f"scan {name!r}: check lists no subsets")
    unknown = [c for c in check if c not in subsets]
    if unknown:
        raise ValueError(f"scan {name!r}: unknown subset(s) {unknown}; define them under subsets")
    until = d.get("until")
    if isinstance(until, str):
        until = date.fromisoformat(until)
    when = d.get("when")
    return Scan(name=name, when=" ".join(str(when).split()) if when else None, check=list(check), until=until)


def select_scan(cfg: Config, *, name: str | None = None, when: str | None = None) -> Scan:
    if name:
        for sc in cfg.scans:
            if sc.name.lower() == name.strip().lower():
                return sc
        raise ValueError(f"No scan named {name!r}. Scans: {', '.join(s.name for s in cfg.scans)}")
    if when:
        w = " ".join(when.split())
        matches = [sc for sc in cfg.scans if sc.when == w]
        if not matches:
            raise ValueError(f"No scan in config.yaml runs at {when!r}; check it matches daily.yml")
        if len(matches) > 1:
            raise ValueError(f"Several scans share the cron {when!r}; merge them into one scan with several subsets")
        return matches[0]
    return cfg.scans[0]
