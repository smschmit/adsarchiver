from datetime import date

import pytest

from adsarchiver.normalize import SchemaError, normalize_items, parse_date


def by_id(ads):
    return {a.ad_id: a for a in ads}


def test_basic_fields(items):
    ads = by_id(normalize_items(items))
    a = ads["4399443807033235"]
    assert a.page_name == "St. Louis Tutoring Co."
    assert a.format == "Image"
    assert a.started == date(2026, 11, 27)
    assert a.platforms == ["Facebook"]
    assert [m.role for m in a.media] == ["image1"]
    assert a.cta == "Book now"


def test_video_has_poster_first(items):
    a = by_id(normalize_items(items))["2235473550731429"]
    assert a.format == "Video"
    assert [m.role for m in a.media] == ["poster", "video"]
    assert a.collation_id == "2905066359886585"


def test_platform_mapping_drops_unknown(items):
    a = by_id(normalize_items(items))["1173392185267222"]
    assert a.platforms == ["Facebook", "Instagram", "Audience Network", "Messenger", "WhatsApp"]


def test_multi_image_is_carousel(items):
    a = by_id(normalize_items(items))["900000000000002"]
    assert a.format == "Carousel"
    assert [m.role for m in a.media] == ["image1", "image2"]


def test_empty_ad_dropped_and_library_url_fallback(items):
    ads = by_id(normalize_items(items))
    assert "900000000000006" not in ads
    assert ads["900000000000004"].library_url.endswith("?id=900000000000004")


def test_duplicate_ids_removed(items):
    assert len(normalize_items(items + items)) == len(normalize_items(items))


def test_schema_change_fails_loudly():
    with pytest.raises(SchemaError):
        normalize_items([{"id": "1", "name": "x"}])


@pytest.mark.parametrize("raw,expected", [
    ("2026-11-27", date(2026, 11, 27)),
    ("2026-11-27T08:00:00Z", date(2026, 11, 27)),
    (1795000000, date(2026, 11, 18)),
    ("1795000000", date(2026, 11, 18)),
    (None, None),
    ("garbage", None),
])
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected
