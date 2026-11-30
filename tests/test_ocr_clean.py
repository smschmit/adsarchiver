"""OCR cleanup for Google ad text. Cases are real lines from the Nov 30 Google backfill."""
import pytest

from adsarchiver.ocr_clean import clean_ocr_text, fix_encoding


@pytest.mark.parametrize("raw, names, domain, want", [
    # logo or favicon characters in front of the name
    ("(fa) Frankenberger Associates Our individualized social skills training builds confidence.",
     ("Frankenberger Associates Learning Solutions Center", "Frankenberger Associates LLC"), None,
     "Frankenberger Associates Our individualized social skills training builds confidence."),
    ("(A) AJ Tutoring Better Results In Half the Time.", ("AJ Tutoring", "Aaron Andrikopoulos"), None,
     "AJ Tutoring Better Results In Half the Time."),
    ("[/] Cambridge Coaching 99th Percentile SAT Tutors", ("Cambridge Coaching",), None,
     "Cambridge Coaching 99th Percentile SAT Tutors"),
    ("Xx StudyPoint We've helped over 50,000 students since 1999", ("StudyPoint", "StudySmart, Inc"), None,
     "StudyPoint We've helped over 50,000 students since 1999"),
    ("wwe Kaplan Biggest Sale of 2026 Is Here.", ("Kaplan", "Kaplan Inc"), None,
     "Kaplan Biggest Sale of 2026 Is Here."),
    ("@ CommLearn Personalized tutoring for K-12 students.",
     ("Commonwealth Learning Center", "Stratford Foundation Inc"), "commlearn.com",
     "CommLearn Personalized tutoring for K-12 students."),
    ("P Prepped and Polished Expert one-to-one tutoring", ("Prepped & Polished", "Prepped and Polished"), None,
     "Prepped and Polished Expert one-to-one tutoring"),
    # logo in front of a display URL; the URL stays
    ("® www.criticalpointprep.com/ The Main Line's trusted choice", ("Critical Point Prep",), None,
     "www.criticalpointprep.com/ The Main Line's trusted choice"),
    (">, www.prepexpert.com/ The Only Test Prep Company", (), None, "www.prepexpert.com/ The Only Test Prep Company"),
    # misread names, at the start and inside the text
    ("s_ IlvyWise Top college admissions counseling. Why choose IlvyWise? Our students",
     ("IvyWise", "IvyWise, LLC"), "ivywise.com",
     "IvyWise Top college admissions counseling. Why choose IvyWise? Our students"),
    ("poe) Qutschool Find arts tutoring", ("Outschool", "Outschool, Inc."), "outschool.com",
     "Outschool Find arts tutoring"),
    ("Dp: [Ihe Princeton Review Score a 515 on the MCAT.", ("The Princeton Review", "The Princeton Review, Inc."), None,
     "The Princeton Review Score a 515 on the MCAT."),
    # arrows, counters, icons and rating stars
    ("We Keep Students Engaged While... Our Locations > Our Programs > FAQs > Test Dates & Registration +4 v",
     (), None, "We Keep Students Engaged While... Our Locations > Our Programs > FAQs > Test Dates & Registration"),
    ("What customers love a9 Reviewers consistently praise the educators who... More v Our Programs >",
     (), None, "What customers love Reviewers consistently praise the educators who... More Our Programs >"),
    ("Online & In-Person. Review insights v Iv Personalized tutoring | [7 Expert instructors i» Comprehensive diagnostics...",
     (), None, "Online & In-Person. Review insights Personalized tutoring Expert instructors Comprehensive diagnostics..."),
    ("Put former admissions deans... Rating for ivywise.com 4.7 HH Hhk do (13)", (), None,
     "Put former admissions deans... Rating for ivywise.com 4.7 (13)"),
    ("K Kaplan - 4.7 * (1K) Learn Why Kaplan's Rated", ("Kaplan",), None, "Kaplan - 4.7 (1K) Learn Why Kaplan's Rated"),
    ("Find My SAT Class ~ View 3 prices from $625.00", (), None, "Find My SAT Class View 3 prices from $625.00"),
    # words split at a line break
    ("Since the release of the Kindle, e- readers have become popular. Pre- Recorded Video Courses", (), None,
     "Since the release of the Kindle, e-readers have become popular. Pre-Recorded Video Courses"),
])
def test_cleans(raw, names, domain, want):
    assert clean_ocr_text(raw, *names, domain=domain) == want


@pytest.mark.parametrize("raw, names", [
    # ad copy that only looks like a logo or a name
    ("A great SAT class can make all the difference for your child's confidence and scores.", ("StudyPoint",)),
    ("Cardinal Education We provide the best private school admissions consulting", ("Cardinal Education",)),
    ("Learn Why Kaplan's Rated Editor's Choice", ("Kaplan",)),
    ("Outschool: Classes for Ages 3-18 Real teachers", ("Outschool",)),
    ("IvyWise - i College Admissions...", ("IvyWise",)),
    # kept on purpose: sitelinks, reviews, URLs, Top pages, ratings, snippets, prices, promotions
    ("www.studyskills.com/curriculum Complete classroom curriculum. Study Skills Curriculum > Teacher Resource Kit >", ()),
    ("Top pages: Class Schedule & Pricing - SAT & ACT Classes", ()),
    ("Rating for kaptest.com 4.7 (1,514) What customers love Reviewers consistently praise the materials", ()),
    ("Courses: Private Test Prep, Academic Tutoring, Admissions Support.", ()),
    ("Program Options > Fall Sale - $300 off SAT Classes Valid Oct 8 - Oct 30", ()),
    ("North Bennet Street School - Boston 3.8 (33) Trade school NBSS", ("North Bennet Street School",)),
    # garbled passages need a person's judgment, so they stay as read
    ("Partner with a dedicated college applicg | # 1 who knows what colleges look for.", ("IvyWise",)),
])
def test_leaves_alone(raw, names):
    assert clean_ocr_text(raw, *names) == raw


def test_keeps_one_line_per_variation():
    raw = "(A) AJ Tutoring Line one +1 v\no AJ Tutoring Line two"
    assert clean_ocr_text(raw, "AJ Tutoring") == "AJ Tutoring Line one\nAJ Tutoring Line two"


def test_fix_encoding():
    assert fix_encoding("Sylvan€™s free consultation") == "Sylvan's free consultation"
    assert fix_encoding("Donâ€™t wait") == "Don’t wait"


def test_empty():
    assert clean_ocr_text(None, "X") is None and clean_ocr_text("", "X") == ""
