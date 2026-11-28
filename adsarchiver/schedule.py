"""When did a cron line last fire? GitHub often starts scheduled runs hours late, so a scheduled run
takes its run date from the time it was due, not the time it started."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/New_York")
_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


def _field(spec: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        rng, _, step = part.partition("/")
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a, b = (int(x) for x in rng.split("-"))
        else:
            a = b = int(rng)
            if step:
                b = hi
        if not (lo <= a <= b <= hi):
            raise ValueError(f"cron field {spec!r} out of range {lo}-{hi}")
        out.update(range(a, b + 1, int(step) if step else 1))
    return out


def _matcher(when: str):
    parts = when.split()
    if len(parts) != 5:
        raise ValueError(f"cron line needs 5 fields: {when!r}")
    mins, hours, doms, months, dows = (_field(p, *r) for p, r in zip(parts, _RANGES))
    if 7 in dows:
        dows.add(0)
    dom_star, dow_star = parts[2] == "*", parts[4] == "*"

    def match(t: datetime) -> bool:
        if t.minute not in mins or t.hour not in hours or t.month not in months:
            return False
        dom_ok, dow_ok = t.day in doms, (t.isoweekday() % 7) in dows
        if dom_star or dow_star:
            return dom_ok and dow_ok
        return dom_ok or dow_ok   # standard cron: either day field may match when both are set
    return match


def last_fire(when: str, now: datetime | None = None, lookback_days: int = 8,
              early_minutes: int = 30) -> datetime | None:
    """Most recent UTC minute matching the cron line (GitHub cron is UTC), at or before `now`.
    A fire up to `early_minutes` ahead also counts, so a trigger that arrives a little early
    is not taken for yesterday's run."""
    match = _matcher(when)
    t = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(second=0, microsecond=0)
    t += timedelta(minutes=early_minutes)
    for _ in range(lookback_days * 24 * 60):
        if match(t):
            return t
        t -= timedelta(minutes=1)
    return None


def scheduled_date(when: str, now: datetime | None = None) -> tuple[date, datetime | None]:
    """(ET date the run was due, UTC time it was due). Falls back to today if no fire is found."""
    due = last_fire(when, now)
    ref = due or (now or datetime.now(timezone.utc))
    return ref.astimezone(TZ).date(), due
