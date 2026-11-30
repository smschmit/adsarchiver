"""Google Ads Transparency subsets: normalizing, config checks, and a weekly scan end to end (no network)."""
import json
from datetime import date
from pathlib import Path

import pytest

from adsarchiver import pipeline
from adsarchiver.apify import RunResult
from adsarchiver.config import select_scan
from adsarchiver.google import normalize_google_items, site_domain
from adsarchiver.models import OrgRow
from adsarchiver.notion import archive_properties, select_google_organizations

from test_scans import write_cfg

FIX = Path(__file__).resolve().parent / "fixtures"
RUN_DATE = date(2026, 11, 30)


@pytest.fixture
def gitems():
    return json.loads((FIX / "google_items.json").read_text())


ORGS = [
    OrgRow("o-adv", "Advantage Testing", None, True, "", "https://www.advantagetesting.com"),
    OrgRow("o-card", "Cardinal Education", None, True, "", "https://www.cardinaleducation.com/"),
    OrgRow("o-ein", "Einstein's Workshop", None, True, "", "https://www.einsteinsworkshop.com/"),
    OrgRow("o-comp", "Compass Education Group (Compass Prep)", None, True, "", "https://www.compassprep.com/"),
    OrgRow("o-crit", "Critical Point Prep", None, True, "", "https://www.criticalpointprep.com"),
    OrgRow("o-out", "Outschool", None, True, "", "https://outschool.com"),
    OrgRow("o-pp", "Prepped & Polished", None, True, "", "https://www.preppedandpolished.com"),
    OrgRow("o-nosite", "No Site Tutors", "https://facebook.com/nosite", True, "", None),
    OrgRow("o-notcomp", "Partner Org", None, False, "", "https://partner.org"),
    OrgRow("o-dup", "Advantage Testing NYC", None, True, "", "advantagetesting.com/nyc"),
]


def by_id(ads):
    return {a.ad_id: a for a in ads}


def index():
    return {d: (r.page_id, r.name) for r, d in
            select_google_organizations(ORGS, competitor=None, notes_contains=[], names=[])}


def test_site_domain():
    assert site_domain("https://www.Example.com/path?x=1") == "example.com"
    assert site_domain("example.org") == "example.org"
    assert site_domain(None) is None


def test_select_google_organizations():
    rows = select_google_organizations(ORGS, competitor=True, notes_contains=[], names=[])
    doms = [d for _, d in rows]
    assert "partner.org" not in doms                       # not a competitor
    assert all(r.website for r, _ in rows)                 # no Website, skipped
    assert doms.count("advantagetesting.com") == 1         # one domain, checked once


def test_normalize_text_ad_with_text(gitems):
    ad = by_id(normalize_google_items(gitems, index(), RUN_DATE))["CR00003334423630053377"]
    assert ad.source == "google" and ad.format == "Text" and ad.platforms == ["Google"]
    assert ad.page_name == "Advantage Testing" and ad.org_page_id == "o-adv"
    assert ad.headline == "Highly Qualified HS Tutors"
    assert "Proven results" in ad.body
    assert ad.versions == 6 and ad.status == "Active"
    assert [m.role for m in ad.media] == ["image1", "image2", "image3", "image4"]   # capped at 4
    assert any("Advertiser account: Advantage Testing, Inc." in n for n in ad.notes)
    # Matches the hash written by the Nov 30 manual backfill, so the scan won't re-archive it.
    assert ad.creative_hash == "2c0722df56990595"


def test_normalize_video_dynamic_and_inactive(gitems):
    ads = by_id(normalize_google_items(gitems, index(), RUN_DATE))
    vid = ads["CR03421025478004178945"]
    assert vid.format == "Video" and vid.platforms == ["YouTube"]
    assert [m.role for m in vid.media] == ["poster"]                     # YouTube page link: poster only
    assert any("youtube.com/watch" in n for n in vid.notes)
    assert vid.landing_url.startswith("https://cardinaleducation.com/")
    dyn = ads["CR05999194771271188481"]
    assert dyn.headline is None and "Independent School Admissions" in dyn.body   # placeholder dropped
    compass = ads["CR13662684061162799105"]
    assert "&amp;" not in compass.body and compass.landing_url == "https://www.compassprep.com/classes/act"
    assert all(not m.url.startswith("data:") for m in compass.media)
    assert ads["CR07069706736914923521"].status == "Inactive"            # last shown Nov 6


def test_normalize_ocr_text_and_outside_advertiser(gitems):
    ads = by_id(normalize_google_items(gitems, index(), RUN_DATE))
    ocr = ads["CR07056685151987695617"]
    assert ocr.headline.startswith("Boston Tutoring") and ocr.landing_url == "https://www.preppedandpolished.com/"
    assert ocr.body.startswith("Prepped and Polished Expert one-to-one tutoring")    # "P" logo read as text dropped
    teacher = ads["CR04806190939640954881"]                               # an Outschool teacher's own account
    assert teacher.org_page_id == "o-out"
    assert any("Susana Lezcano Matias" in n for n in teacher.notes)
    empty = ads["CR04976357784426643457"]                                  # no variations at all
    assert empty.creative_hash and any("No text found" in n for n in empty.notes)


def test_archive_properties_google(gitems):
    ads = by_id(normalize_google_items(gitems, index(), RUN_DATE))
    props = archive_properties(ads["CR07069706736914923521"], [], "o-crit", RUN_DATE, [])
    assert props["Status at Capture"]["select"]["name"] == "Inactive"
    assert props["Format"]["select"]["name"] == "Text"
    assert props["Advertiser"]["relation"] == [{"id": "o-crit"}]
    assert props["Ad Library URL"]["url"].startswith("https://adstransparency.google.com/")


@pytest.mark.parametrize("mutate,msg", [
    (lambda r: r["subsets"]["google_competitors"].pop("actor"), "need an actor"),
    (lambda r: r["subsets"]["google_competitors"]["input"].pop("resultsLimit"), "resultsLimit"),
    (lambda r: r["subsets"]["google_competitors"].update(lookback_days=90), "lookback_days"),
])
def test_google_config_rejects(tmp_path, mutate, msg):
    from adsarchiver.config import load_config
    with pytest.raises(ValueError, match=msg):
        load_config(write_cfg(tmp_path, mutate))


class FakeApify:
    """Meta runs return nothing; the Google run returns the fixture."""
    def __init__(self, gitems):
        self.gitems, self.starts = gitems, []

    def run_and_wait(self, actor, run_input, cap, timeout):
        self.starts.append((actor, run_input, cap, timeout))
        return RunResult(f"run{len(self.starts)}", "SUCCEEDED", f"ds{len(self.starts)}", 0.05, False, None)

    def dataset_items(self, ds, fields=None):
        actor = self.starts[int(ds[2:]) - 1][0]
        return self.gitems if "google" in actor else []


class FakeNotion:
    def __init__(self, existing_ids=()):
        self.pages, self.existing_ids = [], set(existing_ids)

    def organizations(self, ds):
        return ORGS

    def existing_archive_keys(self, ds):
        return self.existing_ids, {"2c0722df56990595"}      # Advantage ad already archived by hash

    def upload_file(self, f):
        raise AssertionError("no media in this test")

    def create_page(self, ds, props, children=None):
        self.pages.append((ds, props, children))
        return {"url": f"https://notion.so/{len(self.pages)}"}


def test_weekly_scan_runs_meta_and_google(monkeypatch, cfg, tmp_path, gitems):
    fake, notion = FakeApify(gitems), FakeNotion(existing_ids={"CR07069706736914923521"})
    monkeypatch.setattr(pipeline, "_apify", lambda: fake)
    monkeypatch.setattr(pipeline, "Notion", lambda token: notion)
    monkeypatch.setenv("NOTION_TOKEN", "dummy")
    scan = select_scan(cfg, name="Weekly competitors")
    s = pipeline.run(cfg, scan, dry_run=False, download_media=False, out_dir=tmp_path, run_date=RUN_DATE)

    assert s.status == "Succeeded", s.errors
    meta = [x for x in fake.starts if "facebook" in x[0]]
    google = [x for x in fake.starts if "google" in x[0]]
    assert len(meta) == 1 and len(google) == 1               # one Meta page (No Site Tutors), one Google run
    actor, inp, cap, timeout = google[0]
    assert cap == 0.75 and timeout == 90 and inp["ocr"] is True and inp["resultsLimit"] == 15
    assert inp["startDate"] == "2026-11-23" and inp["endDate"] == "2026-11-30"
    assert "partner.org" not in inp["domains"] and inp["domains"].count("advantagetesting.com") == 1

    archived = {a.ad.ad_id for a in s.archived}
    assert "CR07069706736914923521" not in archived           # already archived by Ad ID
    assert "CR00003334423630053377" not in archived           # already archived by creative hash
    assert s.already_archived == 2 and s.collapsed == 0       # Google creatives are never collapsed
    assert len(archived) == len(gitems) - 2
    rows = [p for ds, p, _ in notion.pages if ds == cfg.archive_ds]
    assert all(p["Advertiser"]["relation"] for p in rows)
    checks = {c.url: c for c in s.page_checks if c.subset == "google_competitors"}
    assert checks["advantagetesting.com"].active_ads == 1 and checks["criticalpointprep.com"].active_ads == 1
