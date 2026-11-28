"""End-to-end pipeline with fake Notion and fake media downloads (no network)."""
import json
from datetime import date

import pytest

from adsarchiver import pipeline
from adsarchiver.media import LocalFile, sniff
from adsarchiver.models import OrgRow, UploadedFile
from adsarchiver.notion import Notion

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 100


def test_sniff():
    assert sniff(JPEG[:16]) == ("image/jpeg", "jpg")
    assert sniff(PNG[:16]) == ("image/png", "png")
    assert sniff(MP4[:16]) == ("video/mp4", "mp4")
    assert sniff(b"<html>nope</html>") is None


class FakeNotion:
    def __init__(self, existing_ids=(), fail_ad=None):
        self.pages, self.uploads = [], []
        self.existing_ids = set(existing_ids)
        self.fail_ad = fail_ad

    def existing_archive_keys(self, ds):
        return self.existing_ids, set()

    def organizations(self, ds):
        return [OrgRow("org-northside", "Northside Tutoring", None)]

    def upload_file(self, f: LocalFile):
        self.uploads.append(f.filename)
        return UploadedFile(f.role, f.filename, f.content_type, f"up-{len(self.uploads)}")

    def create_page(self, ds, props, children=None):
        ad_id = "".join(t["text"]["content"] for t in props.get("Ad ID", {}).get("rich_text", []))
        if self.fail_ad and ad_id == self.fail_ad:
            raise RuntimeError("notion said no")
        self.pages.append((ds, props))
        return {"url": f"https://notion.so/{len(self.pages)}"}


@pytest.fixture
def fake_env(monkeypatch, tmp_path, items):
    input_file = tmp_path / "items.json"
    input_file.write_text(json.dumps(items))

    def fake_download(ad, dest, session, max_bytes):
        dest.mkdir(parents=True, exist_ok=True)
        files = []
        for ref in ad.media:
            data, ct, ext = (MP4, "video/mp4", "mp4") if ref.role == "video" else (PNG, "image/png", "png")
            p = dest / f"x_{ad.ad_id}_{ref.role}.{ext}"
            p.write_bytes(data)
            files.append(LocalFile(ref.role, p, p.name, ct, len(data)))
        return files, []

    monkeypatch.setattr(pipeline, "download_ad_media", fake_download)
    monkeypatch.setenv("NOTION_TOKEN", "dummy")
    return input_file


def run_with(monkeypatch, cfg, fake_env, tmp_path, notion, dry_run=False):
    monkeypatch.setattr(pipeline, "Notion", lambda token: notion)
    return pipeline.run(cfg, cfg.scans[0], dry_run=dry_run, input_file=str(fake_env), out_dir=tmp_path / "out",
                        run_date=date(2026, 11, 28))


def test_full_run(monkeypatch, cfg, fake_env, tmp_path):
    n = FakeNotion()
    s = run_with(monkeypatch, cfg, fake_env, tmp_path, n)
    assert s.status == "Succeeded", s.errors
    archive_rows = [p for ds, p in n.pages if ds == cfg.archive_ds]
    run_rows = [p for ds, p in n.pages if ds == cfg.runs_ds]
    names = {p["Notes"]["rich_text"][0]["text"]["content"].split(" · ")[0] for p in archive_rows}
    assert len(archive_rows) == 5          # 9 items: drama, nurse, empty dropped; Blue Summit collapsed
    assert "DramaBox-Romantic reels10" not in names
    assert len(run_rows) == 1 and run_rows[0]["Archived"] == {"number": 5}
    # most-tagged ad first; Blue Summit has AP/STEM, January start, Limited spots, Test prep
    first = archive_rows[0]
    assert first["Ad"]["title"][0]["text"]["content"].startswith("Blue Summit Tutors:")
    # Northside linked by name match
    ns = next(p for p in archive_rows if "Northside" in p["Ad"]["title"][0]["text"]["content"])
    assert ns["Advertiser"] == {"relation": [{"id": "org-northside"}]}
    assert [f["name"].rsplit("_", 1)[1] for f in ns["Media"]["files"]] == ["poster.png", "video.mp4"]
    assert (tmp_path / "out" / "2026-11-28" / "summary.json").exists()
    assert not any((tmp_path / "out" / "2026-11-28" / "media").glob("*/*")), "media cleaned up"


def test_rerun_skips_existing(monkeypatch, cfg, fake_env, tmp_path):
    first = FakeNotion()
    run_with(monkeypatch, cfg, fake_env, tmp_path, first)
    archived_ids = {"".join(t["text"]["content"] for t in p["Ad ID"]["rich_text"])
                    for ds, p in first.pages if ds == cfg.archive_ds}
    second = FakeNotion(existing_ids=archived_ids)
    s = run_with(monkeypatch, cfg, fake_env, tmp_path, second)
    assert len(s.archived) == 0 and s.already_archived == 5


def test_dry_run_writes_nothing(monkeypatch, cfg, fake_env, tmp_path):
    n = FakeNotion()
    s = run_with(monkeypatch, cfg, fake_env, tmp_path, n, dry_run=True)
    assert n.pages == [] and n.uploads == []
    assert len(s.archived) == 5


def test_one_bad_row_is_partial_not_fatal(monkeypatch, cfg, fake_env, tmp_path):
    n = FakeNotion(fail_ad="2235473550731429")
    s = run_with(monkeypatch, cfg, fake_env, tmp_path, n)
    assert s.status == "Partial"
    assert len(s.archived) == 4
    assert any("notion said no" in e for e in s.errors)


class FakeResp:
    def __init__(self, data):
        self.status_code, self._data, self.text, self.headers = 200, data, "", {}

    def json(self):
        return self._data


class FakeSession:
    def __init__(self):
        self.headers, self.calls = {}, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return FakeResp({"id": "fu1", "url": "https://notion.so/p"})


def test_upload_single_and_multi_part(tmp_path, monkeypatch):
    import adsarchiver.notion as nmod
    monkeypatch.setattr(nmod, "SINGLE_PART_MAX", 50)
    monkeypatch.setattr(nmod, "PART_SIZE", 40)
    sess = FakeSession()
    n = Notion("tok", session=sess, per_second=0)
    small = tmp_path / "s.jpg"; small.write_bytes(JPEG[:30])
    big = tmp_path / "b.mp4"; big.write_bytes(MP4[:100])
    n.upload_file(LocalFile("image1", small, "s.jpg", "image/jpeg", 30))
    n.upload_file(LocalFile("video", big, "b.mp4", "video/mp4", 100))
    paths = [c[1].replace(nmod.API, "") for c in sess.calls]
    assert paths == ["/file_uploads", "/file_uploads/fu1/send",
                     "/file_uploads", "/file_uploads/fu1/send", "/file_uploads/fu1/send",
                     "/file_uploads/fu1/send", "/file_uploads/fu1/complete"]
    assert sess.calls[2][2]["json"]["number_of_parts"] == 3
    assert sess.calls[1][2]["files"]["file"][2] == "image/jpeg"
    assert sess.headers["Notion-Version"] == "2025-09-03"
    assert "Content-Type" not in sess.headers          # multipart sends must set their own


def test_create_page_parent(tmp_path):
    sess = FakeSession()
    Notion("tok", session=sess, per_second=0).create_page("ds-1", {"Ad": {}})
    assert sess.calls[0][2]["json"]["parent"] == {"type": "data_source_id", "data_source_id": "ds-1"}


def test_apify_cap_in_request():
    from adsarchiver.apify import Apify

    class S(FakeSession):
        def request(self, method, url, **kw):
            self.calls.append((method, url, kw))
            return FakeResp({"data": {"id": "run1", "status": "SUCCEEDED", "defaultDatasetId": "ds1",
                                      "usageTotalUsd": 0.24}})

    s = S()
    res = Apify("tok", session=s).run_and_wait("a~b", {"x": 1}, 0.40, 1)
    method, url, kw = s.calls[0]
    assert method == "POST" and url.endswith("/acts/a~b/runs")
    assert kw["params"] == {"maxTotalChargeUsd": "0.40"}
    assert res.cost_usd == 0.24 and not res.partial
    assert len(s.calls) == 1                            # already terminal, no polling


def test_resolve_input_yesterday(cfg):
    sub = cfg.subsets["keyword_search"]
    assert pipeline.resolve_input(sub, date(2026, 12, 1))["onlyAdsNewerThan"] == "2026-11-30"
