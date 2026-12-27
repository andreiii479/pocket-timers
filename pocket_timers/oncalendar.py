"""Work out when an OnCalendar= schedule fires next, without systemd.

Only daily schedules are supported: a time of day, optionally after `*-*-*`.

    *-*-* 03:30:00       every day at 03:30
    *:00/15              every 15 minutes
    10..18:00            every hour from 10:00 to 18:00
    00/3:45              00:45, 03:45, 06:45 and so on
    *-*-* *:20,50:00     twice an hour

Anything else raises ValueError. A schedule that is misread runs at the wrong
time and nobody notices, so refusing it is safer than guessing.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from itertools import product
from zoneinfo import ZoneInfo

FIELDS = (("hour", 0, 23), ("minute", 0, 59), ("second", 0, 59))
# A daily schedule can only miss a day when the clocks change, so a few days
# of searching is always enough.
SEARCH_DAYS = 8


def parse(expr: str) -> tuple[set[int], set[int], set[int]]:
    """The hours, minutes and seconds an expression allows."""
    words = expr.split()
    if len(words) == 2 and words[0] == "*-*-*":
        words = words[1:]
    if len(words) != 1 or ":" not in words[0]:
        raise ValueError(f"unsupported schedule {expr!r}: only daily schedules "
                         f"such as '*-*-* 03:30:00' or '*:00/15' work")
    parts = words[0].split(":")
    if len(parts) == 2:
        parts.append("0")
    if len(parts) != 3:
        raise ValueError(f"cannot read the time in {expr!r}")
    try:
        hours, minutes, seconds = (
            _field(text, *field) for text, field in zip(parts, FIELDS))
    except ValueError as e:
        raise ValueError(f"cannot read {expr!r}: {e}") from None
    return hours, minutes, seconds


def _field(text: str, name: str, low: int, high: int) -> set[int]:
    """The values one field allows. `5/10` means from 5, every 10, to the end."""
    allowed: set[int] = set()
    for part in text.split(","):
        span, slash, step_text = part.partition("/")
        step = _number(step_text, name) if slash else 1
        if span == "*":
            first, last = low, high
        elif ".." in span:
            first, last = (_number(n, name) for n in span.split("..", 1))
        else:
            first = _number(span, name)
            last = high if slash else first
        if step < 1 or not low <= first <= last <= high:
            raise ValueError(f"{name} {part!r} is out of range")
        allowed.update(range(first, last + 1, step))
    return allowed


def _number(text: str, name: str) -> int:
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError(f"{name} {text!r} is not a number")
    return int(text)


def next_elapse(expr: str, after: datetime, zone: ZoneInfo) -> datetime:
    """The first moment after `after` that `expr` allows, in UTC.

    Schedules are written in local time, so the search runs on local clock
    readings and only the answer is converted. Two hours a year are special:

    * Clocks go forward: the skipped hour does not exist, so nothing can run
      in it. Python builds such a time without complaint, hence `_exists`.
    * Clocks go back: one hour happens twice. systemd carries on from whatever
      the clock reads now, and `fold` says which of the two passes that is.
    """
    allowed = [sorted(values) for values in parse(expr)]
    local = after.astimezone(zone)
    now = local.replace(tzinfo=None)
    for offset in range(SEARCH_DAYS):
        day = now.date() + timedelta(days=offset)
        for h, m, s in product(*allowed):
            reading = datetime(day.year, day.month, day.day, h, m, s)
            if reading <= now:
                continue
            found = reading.replace(tzinfo=zone,
                                    fold=local.fold if offset == 0 else 0)
            if _exists(found, zone):
                return found.astimezone(timezone.utc)
    raise ValueError(f"{expr!r} never fires")


def _exists(moment: datetime, zone: ZoneInfo) -> bool:
    """False for a clock reading that was skipped when the clocks went forward:
    converted to UTC and back, it comes out as a different time."""
    back = moment.astimezone(timezone.utc).astimezone(zone)
    return back.replace(tzinfo=None) == moment.replace(tzinfo=None)


def next_of(calendars, after: datetime, zone: ZoneInfo) -> datetime:
    """The earliest next run across several OnCalendar= lines."""
    return min(next_elapse(expr, after, zone) for expr in calendars)
