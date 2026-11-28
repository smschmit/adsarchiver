from adsarchiver.dedupe import collapse_versions, creative_hash, drop_existing
from adsarchiver.filters import apply_filters
from adsarchiver.normalize import normalize_items


def kept(cfg, items):
    return apply_filters(normalize_items(items), cfg.filters)[0]


def test_collation_groups_collapse(cfg, items):
    reps, folded = collapse_versions(kept(cfg, items))
    blue = [a for a in reps if a.page_name == "Blue Summit Tutors"]
    assert len(blue) == 1
    rep = blue[0]
    assert rep.ad_id == "900000000000002"           # earliest start date wins
    assert rep.other_versions == ["900000000000003"]
    assert rep.versions == 3                          # Meta's collationCount beats our group size
    assert folded == 1


def test_same_text_without_collation_id_collapses(cfg, items):
    for i in items:
        if i["pageName"] == "Blue Summit Tutors":
            i["collationId"] = None
    reps, folded = collapse_versions(kept(cfg, items))
    assert sum(a.page_name == "Blue Summit Tutors" for a in reps) == 1
    assert folded == 1


def test_collapse_disabled(cfg, items):
    ads = kept(cfg, items)
    reps, folded = collapse_versions(ads, enabled=False)
    assert folded == 0 and len(reps) == len(ads)
    assert all(a.creative_hash for a in reps)


def test_hash_ignores_case_and_whitespace():
    assert creative_hash("Acme ", "Hello   World\n") == creative_hash("acme", "hello world")
    assert creative_hash("Acme", "Hello") != creative_hash("Other", "Hello")


def test_drop_existing_by_any_version_id_or_hash(cfg, items):
    reps, _ = collapse_versions(kept(cfg, items))
    n = len(reps)
    fresh, skipped = drop_existing(reps, {"900000000000003"}, set())   # a non-representative version
    assert skipped == 1 and len(fresh) == n - 1
    h = next(a.creative_hash for a in reps if a.page_name == "Northside Tutoring")
    fresh, skipped = drop_existing(reps, set(), {h})
    assert skipped == 1


def test_same_headline_different_collation_ids_collapse():
    from adsarchiver.models import Ad

    def ecare(i, cid, n, body):
        return Ad(ad_id=str(i), page_id="9", page_name="eCare Behavioral Health Institute", page_url=None,
                  page_categories=[], headline="Free Children's Executive Function Masterclass. December 10.",
                  body=body, cta=None, landing_url=None, library_url="", started=None, format="Video",
                  platforms=[], media=[], collation_id=cid, collation_count=n)

    ads = [ecare(1, "a", 6, "v1"), ecare(2, "b", 2, "v2"), ecare(3, "c", 3, "v3"), ecare(4, None, 1, "v4")]
    reps, folded = collapse_versions(ads)
    assert len(reps) == 1 and folded == 3
    assert reps[0].versions == 6 + 2 + 3 + 1


def test_short_generic_headline_does_not_merge():
    from adsarchiver.models import Ad
    mk = lambda i, body: Ad(ad_id=str(i), page_id="1", page_name="Acme", page_url=None, page_categories=[],
                            headline="Learn more", body=body, cta=None, landing_url=None, library_url="",
                            started=None, format="Image", platforms=[], media=[])
    reps, _ = collapse_versions([mk(1, "SAT prep"), mk(2, "AP Physics")])
    assert len(reps) == 2
