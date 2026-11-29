from datetime import date

import pytest

from adsarchiver.dedupe import collapse_versions
from adsarchiver.filters import apply_filters
from adsarchiver.models import RunSummary, UploadedFile
from adsarchiver.normalize import normalize_items
from adsarchiver.notion import (ad_title, archive_properties, match_org, norm_fb_url, norm_name, rich_text,
                                run_properties, short_name)

ARCHIVE_PROPS = {"Ad", "Advertiser", "Format", "Media", "Headline", "Body Text", "CTA", "Landing URL",
                 "Ad Library URL", "Ad ID", "Started", "Platforms", "Status at Capture", "Captured", "Notes",
                 "Tags", "Versions", "Source", "Creative Hash"}
RUN_PROPS = {"Run", "Run Date", "Status", "Apify Run ID", "Apify Cost", "Ads Fetched", "Kept", "Dropped",
             "Collapsed", "Already Archived", "Archived", "File Failures", "Archived Ads", "Unrecognized Pages",
             "Errors", "Log URL"}


@pytest.fixture
def reps(cfg, items):
    return collapse_versions(apply_filters(normalize_items(items), cfg.filters)[0])[0]


def test_rich_text_chunks_long_text():
    rt = rich_text("x" * 4500)
    assert [len(r["text"]["content"]) for r in rt] == [2000, 2000, 500]
    assert rich_text("") == [] and rich_text(None) == []
    assert len(rich_text("y" * 300_000)) == 100


@pytest.mark.parametrize("text", ["a" * 1999 + "\U0001F985" + "b" * 50, "\U0001F381 Free trial! " * 400],
                         ids=["emoji-at-boundary", "repeated-emoji"])
def test_rich_text_chunks_respect_utf16_length(text):
    rt = rich_text(text)
    chunks = [r["text"]["content"] for r in rt]
    assert "".join(chunks) == text
    assert all(len(c.encode("utf-16-le")) // 2 <= 2000 for c in chunks)


def test_archive_properties(reps):
    ad = next(a for a in reps if a.page_name == "Blue Summit Tutors")
    files = [UploadedFile("image1", "a.jpg", "image/jpeg", "u1"), UploadedFile("image2", "b.png", "image/png", "u2")]
    p = archive_properties(ad, files, "org-page-id", date(2026, 11, 28), ["image3: download failed"])
    assert set(p) <= ARCHIVE_PROPS
    assert p["Media"]["files"][0] == {"type": "file_upload", "file_upload": {"id": "u1"}, "name": "a.jpg"}
    assert p["Advertiser"] == {"relation": [{"id": "org-page-id"}]}
    assert p["Source"] == {"select": {"name": "Auto"}}
    assert p["Versions"] == {"number": 3}
    assert p["Captured"]["date"]["start"] == "2026-11-28"
    assert p["Started"]["date"]["start"] == "2026-11-26"
    assert {t["name"] for t in p["Tags"]["multi_select"]} >= {"AP/STEM", "January start", "Limited spots"}
    notes = p["Notes"]["rich_text"][0]["text"]["content"]
    assert "900000000000003" in notes and "download failed" in notes
    assert not notes.startswith("Blue Summit")      # linked, so no name prefix


def test_unlinked_advertiser_goes_first_in_notes(reps):
    ad = next(a for a in reps if a.page_name == "Northside Tutoring")
    p = archive_properties(ad, [], None, date(2026, 11, 28), [])
    assert "Advertiser" not in p
    assert p["Notes"]["rich_text"][0]["text"]["content"].startswith("Northside Tutoring · ")


def test_titles():
    assert short_name("Acme Tutoring - Boston") == "Acme Tutoring"
    assert short_name("Math Tutoring in St. Louis | St. Louis Tutoring Co.") == "Math Tutoring in St. Louis"
    assert short_name("Dave Tutors Math") == "Dave Tutors Math"


def test_ad_title_falls_back_to_body(reps):
    ad = next(a for a in reps if a.page_name == "Northside Tutoring")
    ad.headline = None
    assert ad_title(ad) == "Northside Tutoring: Explore TLC access and plan options"


@pytest.mark.parametrize("url,key", [
    ("https://www.facebook.com/NorthsideTutoring/", "northsidetutoring"),
    ("facebook.com/NorthsideTutoring?ref=x", "northsidetutoring"),
    ("https://m.facebook.com/100063643224796/", "id:100063643224796"),
    ("https://www.facebook.com/profile.php?id=61596918560399", "id:61596918560399"),
    ("https://www.facebook.com/pages/Some-Name/123456789", "id:123456789"),
    ("https://instagram.com/acme", None),
    (None, None),
])
def test_norm_fb_url(url, key):
    assert norm_fb_url(url) == key


def test_match_org(reps):
    ad = next(a for a in reps if a.page_name == "Northside Tutoring")
    assert match_org(ad, {"id:100063643224796": "p1"}, {}) == "p1"
    assert match_org(ad, {}, {norm_name("Northside Tutoring LLC"): "p2"}) == "p2"
    assert match_org(ad, {}, {}) is None


def test_run_properties():
    s = RunSummary(run_date=date(2026, 11, 28), apify_run_id="r1", apify_cost_usd=0.238, fetched=466,
                   errors=["boom"], log_url="https://github.com/x/y/actions/runs/1")
    p = run_properties(s)
    assert set(p) <= RUN_PROPS
    assert p["Apify Cost"] == {"number": 0.238}
    assert p["Run"]["title"][0]["text"]["content"] == "2026-11-28 scan"
