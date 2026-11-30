"""Scans and subsets: config validation, workflow sync, page-based subsets end to end (no network)."""
import copy
import re
from datetime import date
from pathlib import Path

import pytest
import yaml

from adsarchiver import pipeline
from adsarchiver.__main__ import main
from adsarchiver.apify import RunResult
from adsarchiver.config import load_config, select_scan
from adsarchiver.models import OrgRow
from adsarchiver.notion import run_children, run_properties, select_organizations

ROOT = Path(__file__).resolve().parent.parent


def workflow_crons() -> list[str]:
    wf = (ROOT / ".github/workflows/daily.yml").read_text()
    return [" ".join(m.split()) for m in re.findall(r'-\s*cron:\s*"([^"]+)"', wf)]


def test_workflow_schedule_matches_config(cfg):
    assert sorted(workflow_crons()) == sorted(s.when for s in cfg.scans if s.when), \
        "Every scan's 'when' must appear once under schedule: in daily.yml, and nothing else"


def test_select_scan(cfg):
    assert select_scan(cfg).name == "Daily keyword search"
    assert select_scan(cfg, when="13 14 * * 0").check == ["all_competitors", "google_competitors"]
    assert select_scan(cfg, name="weekly COMPETITORS").when == "13 14 * * 0"
    assert select_scan(cfg, name="Cyber Monday competitors").until == date(2026, 11, 30)
    with pytest.raises(ValueError):
        select_scan(cfg, when="0 0 * * *")
    with pytest.raises(ValueError):
        select_scan(cfg, name="nope")


def write_cfg(tmp_path, mutate):
    raw = yaml.safe_load((ROOT / "config.yaml").read_text())
    raw = copy.deepcopy(raw)
    mutate(raw)
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(raw))
    return p


@pytest.mark.parametrize("mutate,msg", [
    (lambda r: r["scans"][0].update(check=["missing"]), "unknown subset"),
    (lambda r: r["subsets"]["all_competitors"].update(max_charge_usd=1.5), "max_charge_usd"),
    (lambda r: r["subsets"]["all_competitors"].update(kind="magic"), "kind must be"),
    (lambda r: r["apify"].update(max_charge_per_scan_usd=5), "looks like a typo"),
    (lambda r: r["scans"][1].update(when=r["scans"][0]["when"]), "share a 'when'"),
    (lambda r: r["subsets"].update(x={"kind": "pages", "max_charge_usd": 0.25}), "pages list"),
    (lambda r: (r["subsets"].update(big={"kind": "pages", "max_charge_usd": 1.0,
                                         "pages": [f"https://facebook.com/p{i}" for i in range(41)]}),
                r["scans"][0].update(check=["big"])), "could cost up to"),
])
def test_config_rejects(tmp_path, mutate, msg):
    with pytest.raises(ValueError, match=msg):
        load_config(write_cfg(tmp_path, mutate))


ORGS = [
    OrgRow("o1", "Alpha Tutors", "https://www.facebook.com/alphatutors", True, "Metricool watchlist (Core)"),
    OrgRow("o2", "Beta Prep", "https://facebook.com/betaprep/", True, ""),
    OrgRow("o3", "Gamma Kids", "https://www.facebook.com/gammakids", False, ""),
    OrgRow("o4", "No FB Co", None, True, ""),
    OrgRow("o5", "Alpha dup", "https://m.facebook.com/AlphaTutors", True, ""),
]


def test_select_organizations():
    comp = select_organizations(ORGS, competitor=True, notes_contains=[], names=[])
    assert [r.name for r in comp] == ["Alpha dup", "Beta Prep"]
    assert len(comp) == 2                                    # no FB URL skipped, duplicate URL once
    core = select_organizations(ORGS, competitor=True, notes_contains=["Metricool watchlist", "core"], names=[])
    assert [r.name for r in core] == ["Alpha Tutors"]
    named = select_organizations(ORGS, competitor=None, notes_contains=[], names=["gamma kids"])
    assert [r.name for r in named] == ["Gamma Kids"]


def item(ad_id, page, url, body="Spring cohort now enrolling", **kw):
    return {"adArchiveId": ad_id, "pageName": page, "pageUrl": url, "bodyText": body,
            "pageCategories": kw.pop("cats", ["Local business"]), "imageUrls": [], **kw}


class FakeApify:
    def __init__(self, by_page, cost=0.03):
        self.by_page, self.cost, self.starts = by_page, cost, []

    def run_and_wait(self, actor, run_input, cap, timeout):
        self.starts.append((run_input, cap))
        n = len(self.starts)
        return RunResult(f"run{n}", "SUCCEEDED", f"ds{n}", self.cost, False,
                         "Skipped 1 page without an Ads Library page" if n == 1 else None)

    def dataset_items(self, ds):
        inp, _ = self.starts[int(ds[2:]) - 1]
        out = []
        for u in inp.get("pageUrls", []):
            out.extend(self.by_page.get(u, []))
        return out


class FakeNotion:
    def __init__(self, orgs):
        self.orgs, self.pages = orgs, []

    def organizations(self, ds):
        return self.orgs

    def existing_archive_keys(self, ds):
        return {"900"}, set()

    def upload_file(self, f):
        raise AssertionError("no media in this test")

    def create_page(self, ds, props, children=None):
        self.pages.append((ds, props, children))
        return {"url": f"https://notion.so/{len(self.pages)}"}


def test_competitor_scan_end_to_end(monkeypatch, cfg, tmp_path):
    orgs = [OrgRow(f"o{i}", f"Comp {i:02d}", f"https://www.facebook.com/comp{i}", True, "") for i in range(45)]
    orgs.append(OrgRow("blk", "Miko", "https://www.facebook.com/miko", True, ""))   # blocklisted page name
    by_page = {
        "https://www.facebook.com/comp1": [item("101", "Comp 01", "https://www.facebook.com/comp1",
                                                body="Holiday gift cards for our bakery")],   # not education text
        "https://www.facebook.com/comp2": [item(str(200 + i), "Comp 02", "https://www.facebook.com/comp2",
                                                body=f"AP Calculus ad {i}") for i in range(25)],
        "https://www.facebook.com/comp3": [item("900", "Comp 03", "https://www.facebook.com/comp3")],  # archived
        "https://www.facebook.com/miko": [item("777", "Miko", "https://www.facebook.com/miko")],
    }
    fake = FakeApify(by_page)
    notion = FakeNotion(orgs)
    monkeypatch.setattr(pipeline, "_apify", lambda: fake)
    monkeypatch.setattr(pipeline, "Notion", lambda token: notion)
    monkeypatch.setenv("NOTION_TOKEN", "dummy")
    scan = select_scan(cfg, name="Weekly competitors")

    s = pipeline.run(cfg, scan, dry_run=False, download_media=False, out_dir=tmp_path, run_date=date(2026, 11, 29))

    assert s.status == "Succeeded", s.errors
    # 46 pages -> 3 runs of at most 20, each capped at the subset's $0.25, started once
    assert [len(i["pageUrls"]) for i, _ in fake.starts] == [20, 20, 6]
    assert all(cap == 0.25 for _, cap in fake.starts)
    assert all("searchQueries" not in i and i["maxAds"] == 25 for i, _ in fake.starts)
    assert s.apify_cost_usd == pytest.approx(0.09)
    archived = {a.ad.ad_id for a in s.archived}
    assert "101" in archived                     # competitor ads skip the education filter
    assert "777" not in archived                 # blocklist still applies
    assert "900" not in archived and s.already_archived == 1
    checks = {c.name: c for c in s.page_checks}
    assert len(checks) == 46 and checks["Comp 02"].active_ads == 25 and checks["Comp 05"].active_ads == 0

    ds, props, children = next(p for p in notion.pages if p[0] == cfg.runs_ds)
    assert props["Run"]["title"][0]["text"]["content"] == "2026-11-29 Weekly competitors"
    text = [b[b["type"]]["rich_text"][0]["text"]["content"] for b in children]
    assert "Comp 02: 25+ active ads" in text and "Comp 05: none" in text
    assert any("Skipped 1 page" in t for t in text)
    assert len(children) <= 100


def test_scan_budget_limits_runs(monkeypatch, cfg, tmp_path):
    cfg = copy.copy(cfg)
    cfg.max_charge_per_scan_usd = 0.50
    orgs = [OrgRow(f"o{i}", f"Comp {i}", f"https://www.facebook.com/c{i}", True, "") for i in range(60)]
    fake = FakeApify({})
    monkeypatch.setattr(pipeline, "_apify", lambda: fake)
    monkeypatch.setattr(pipeline, "Notion", lambda token: FakeNotion(orgs))
    monkeypatch.setenv("NOTION_TOKEN", "dummy")
    s = pipeline.run(cfg, select_scan(cfg, name="Weekly competitors"), dry_run=True, download_media=False,
                     out_dir=tmp_path, run_date=date(2026, 11, 29))
    assert len(fake.starts) == 2 and s.status == "Partial"
    assert any("budget covers 2" in e for e in s.errors)


def test_run_title_and_children_for_keyword_scan(cfg):
    from adsarchiver.models import RunSummary
    s = RunSummary(run_date=date(2026, 12, 1), scan="Daily keyword search", subsets=["keyword_search"])
    assert run_properties(s)["Run"]["title"][0]["text"]["content"] == "2026-12-01 Daily keyword search"
    assert len(run_children(s)) == 1


def test_cli_until_skips_expired_scheduled_scan(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    called = []
    monkeypatch.setattr("adsarchiver.__main__.run", lambda *a, **k: called.append(1))
    rc = main(["run", "--when", "13 14 30 11 *", "--date", "2027-11-30", "--dry-run"])
    assert rc == 0 and not called
    assert "ended on 2026-11-30" in capsys.readouterr().out


def test_12_hour_scans_check_google_with_short_lookback(cfg):
    for when in ("23 0,12 1 12 *", "23 0 2 12 *"):
        assert select_scan(cfg, when=when).check == ["all_competitors", "google_competitors_12h"]
    g = cfg.subsets["google_competitors_12h"]
    assert g.lookback_days == 2 and g.max_charge_usd == 0.75 and g.input["ocr"] is True
