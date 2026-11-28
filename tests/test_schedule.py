"""Late GitHub schedules: date runs by when they were due, and skip a day that already ran."""
from datetime import date, datetime, timezone

import pytest

from adsarchiver.__main__ import main
from adsarchiver.schedule import last_fire, scheduled_date

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def test_late_daily_run_keeps_its_due_date():
    # Due 6:17am ET Nov 28, started 7.5h late (as happened on 2026-11-28)
    assert scheduled_date("17 11 * * *", utc(2026, 11, 28, 18, 54)) == (date(2026, 11, 28), utc(2026, 11, 28, 11, 17))
    # So late it's past midnight ET: still Nov 28's run
    assert scheduled_date("17 11 * * *", utc(2026, 11, 29, 5, 30))[0] == date(2026, 11, 28)


def test_slightly_early_trigger_counts_as_today():
    assert scheduled_date("17 11 * * *", utc(2026, 11, 28, 11, 0))[0] == date(2026, 11, 28)


def test_weekly_and_one_off():
    # Sunday 9:13am ET scan started on Monday
    assert last_fire("13 14 * * 0", utc(2026, 11, 30, 3, 0)) == utc(2026, 11, 29, 14, 13)
    # Cyber Monday scan started Dec 1 still counts as Nov 30, inside its 'until'
    assert scheduled_date("13 14 30 11 *", utc(2026, 12, 1, 6, 0))[0] == date(2026, 11, 30)
    assert last_fire("0 9 * * 7", utc(2026, 11, 30, 0, 0)) == utc(2026, 11, 29, 9, 0)   # 7 = Sunday
    assert last_fire("*/15 1-2 * * *", utc(2026, 11, 28, 2, 50)) == utc(2026, 11, 28, 2, 45)
    with pytest.raises(ValueError):
        last_fire("61 * * * *")


class FakeNotion:
    titles: list[str] = []

    def __init__(self, token):
        pass

    def run_exists(self, ds, title):
        FakeNotion.titles.append(title)
        return title == "2026-11-28 Daily keyword search"


def test_skip_if_done(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("NOTION_TOKEN", "dummy")
    monkeypatch.setattr("adsarchiver.__main__.Notion", FakeNotion)
    called = []
    monkeypatch.setattr("adsarchiver.__main__.run", lambda *a, **k: called.append(k["run_date"]))
    assert main(["run", "--when", "17 11 * * *", "--date", "2026-11-28", "--skip-if-done"]) == 0
    assert not called and "already has '2026-11-28 Daily keyword search'" in capsys.readouterr().out
    # A different day goes ahead (run() is stubbed, so main fails reading its summary; that's fine here)
    with pytest.raises(AttributeError):
        main(["run", "--when", "17 11 * * *", "--date", "2026-11-29", "--skip-if-done"])
    assert called == [date(2026, 11, 29)]
