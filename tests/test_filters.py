from pathlib import Path
from adsarchiver.filters import apply_filters, classify, tag
from adsarchiver.models import Ad
from adsarchiver.normalize import normalize_items


def make(name, cats, body="", headline=None):
    return Ad(ad_id="1", page_id=None, page_name=name, page_url=None, page_categories=cats, headline=headline,
              body=body, cta=None, landing_url=None, library_url="", started=None, format="Image",
              platforms=[], media=[])


def test_sample_items(cfg, items):
    kept, dropped, _ = apply_filters(normalize_items(items), cfg.filters)
    kept_names = {a.page_name for a in kept}
    assert "Blue Summit Tutors" in kept_names
    assert "The Princeton Review SAT & ACT" in kept_names      # vague category, saved by text
    assert "DramaBox-Romantic reels10" not in kept_names       # mentions "tutor" but is a drama app
    assert "ReMar Nurse Test Prep" not in kept_names           # adult nursing exam


# Advertisers Claude kept by hand in the Nov 27 scan, and junk it threw out.
KEEP_NOV27 = [
    "Blue Summit Tutors", "Dave Tutors Math", "MathWorld", "TutelaPrep", "Kyle Wu The SAT Tutor",
    "Fullweek Tutoring", "Acing AP Exams by Supported", "Northside Tutoring", "Sean Prep",
    "Cosmic Concept Tutoring", "Crimson Global Academy", "The Tutoring Den & Enrichment Classes",
    "Kaplan College Prep", "UWorld College Prep", "Truxler College Consulting", "C3 Edu Consulting",
    "Ascent College Consulting", "Essay with Ease", "AdmitYogi", "Princeton College Consulting",
    "Monticello Academy - West Point", "KeepTutors", "True Education Edison", "Tutoring Center Grades Matter",
    "Music Love Academy", "League Bound Consulting", "Gather 'Round Homeschool", "Schoolhouse Online",
]
DROP_NOV27 = [
    "DramaBox-Romantic reels10", "NetShort GLN13", "Ns-rk-10", "VeilShort", "Success Martial Arts",
    "D1 Training East Mesa", "F45 Training Spring Harmony", "Heavenly Heat Saunas", "Matsato",
    "Ai-SolarReels", "Yelp Ads - Los Angeles", "Daily Fiction", "NovelTime-Bound by Stories",
    "Utah Dance House - Dance", "Midnight Pages",
]


def test_nov27_categories(cfg, nov27_pages):
    # Page name + category only (no body text), so this is the harder case.
    pages = {p["pageName"]: p["pageCategories"] for p in nov27_pages}
    for name in KEEP_NOV27:
        assert name in pages, name
        assert classify(make(name, pages[name]), cfg.filters).keep, f"should keep {name} {pages[name]}"
    for name in DROP_NOV27:
        assert name in pages, name
        assert not classify(make(name, pages[name]), cfg.filters).keep, f"should drop {name} {pages[name]}"


def test_text_rescues_vague_category(cfg):
    assert classify(make("Coach Kelly LIVE", ["Product/service"], body="SAT tutoring that works"), cfg.filters).keep
    assert not classify(make("Random Shop", ["Shopping"], body="Gift ideas for him"), cfg.filters).keep


def test_excluded_text_beats_education_category(cfg):
    assert not classify(make("eCare Behavioral Health Institute", ["Education website"],
                             body="Free executive function masterclass for therapists. Earn CEUs."),
                        cfg.filters).keep


def test_case_sensitive_acronyms(cfg):
    # "act" and "sat" as ordinary words must not count as test prep
    assert not classify(make("Some Page", [], body="We sat down to act fast on deals"), cfg.filters).keep
    assert classify(make("Some Page", [], body="Prep for the SAT this spring"), cfg.filters).keep


def test_blocklist_and_allowlist(cfg):
    import copy
    f = copy.deepcopy(cfg.filters)
    f.blocklist_pages.add("blue summit tutors")
    f.allowlist_pages.add("ninja kitchen")
    assert not classify(make("Blue Summit Tutors", ["Education Service"]), f).keep
    assert classify(make("Ninja Kitchen", ["Digital Creator"]), f).keep


def test_tags(cfg):
    ad = make("Blue Summit Tutors", [], headline="Your AP Physics Game Plan",
              body="Small group homeschool classes in Boston. Founding families save $200. Starts January 12. "
                   "Score guarantee. Executive function coaching too. SAT prep and college essay help.")
    t = set(tag(ad, cfg.filters))
    assert t == {"AP/STEM", "EF/study skills", "Boston/MA/NY", "Homeschool group", "Guarantee",
                 "January start", "Limited spots", "Has price", "Test prep", "Admissions"}


def test_tag_names_match_notion_options(cfg):
    notion_options = {"AP/STEM", "EF/study skills", "Boston/MA/NY", "Homeschool group", "Guarantee",
                      "January start", "Limited spots", "Has price", "Test prep", "Admissions"}
    assert set(cfg.filters.tags) <= notion_options


# Junk that slipped through the first live dry run (Nov 27 dataset), with its real categories.
JUNK_NOV27 = [
    ("GForce Gymnastics & Parkour Shakopee", ["Gymanastics", "Sports Instruction", "Sports & Recreation"],
     "Homeschool gymnastics classes for kids"),
    ("Efficient Coach", ["Website"], "Black Friday: become a certified ADHD coach. Executive function training."),
    ("Prepia", ["Education website"], "ATI TEAS exam prep 2026 - 2027. Pass the TEAS."),
    ("Literary Lights", ["Literary Arts"], "Free first chapter. Her tutor had a secret."),
    ("The Teacher Project", ["Education Service"], "Replace your teaching salary in 90 days! Math teachers wanted."),
    ("Limitless On Demand", ["Dentist", "Education website"], "Mastering immediate implants waitlist"),
    ("Miko", ["Toy Store"], "Miko Mini bundle: the AI robot that teaches STEM and coding"),
]


def test_live_run_junk_is_dropped(cfg):
    for name, cats, body in JUNK_NOV27:
        assert not classify(make(name, cats, body=body), cfg.filters).keep, name


def test_generic_subject_words_no_longer_rescue(cfg):
    assert not classify(make("Random Page", ["Website"], body="Learn math with our app"), cfg.filters).keep
    assert classify(make("Random Page", ["Website"], body="Math tutoring for middle schoolers"), cfg.filters).keep
    assert classify(make("Random Page", [], body="Coding classes for kids this winter"), cfg.filters).keep


def test_non_string_list_entry_gives_clear_error(tmp_path):
    import pytest
    from adsarchiver.config import load_config
    src = (Path(__file__).resolve().parent.parent / "config.yaml").read_text()
    bad = src.replace("    - Miko\n", "    - Bad Name: With Colon\n")
    p = tmp_path / "c.yaml"; p.write_text(bad)
    with pytest.raises(ValueError, match="colon"):
        load_config(p)


def test_ma_ny_state_abbrev_tag(cfg):
    assert "Boston/MA/NY" in tag(make("Code Ninjas", [], headline="Free Trial in Medfield, MA"), cfg.filters)
    assert "Boston/MA/NY" in tag(make("X", [], body="Classes in Scarsdale, NY"), cfg.filters)
    assert "Boston/MA/NY" not in tag(make("X", [], body="She has an MA in education"), cfg.filters)
