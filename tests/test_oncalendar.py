import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from pocket_timers.oncalendar import next_elapse, parse

BUCHAREST = ZoneInfo("Europe/Bucharest")

SUPPORTED = [
    "*-*-* 03:30:00", "*-*-* 11:10", "03:30", "*:00/15", "*-*-* *:20,50:00",
    "*:02/5:00", "00/3:45", "10..18:00", "10..23:00/15:00", "00..09:03:00",
    "2..5:15/20:10", "23:59:59", "*:*:00/10", "5/1:00", "0..12/4:30",
]


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


@pytest.mark.parametrize("expr, after, expected", [
    ("03:30", "2026-06-10 12:00", "2026-06-11 00:30"),
    ("*:00/15", "2026-06-10 12:00", "2026-06-10 12:15"),      # strictly after
    ("*:00/15", "2026-06-10 12:14:59", "2026-06-10 12:15"),
    ("5/1:00", "2026-06-10 03:30", "2026-06-10 04:00"),       # 5, 6, 7 ...
    ("23:59:59", "2026-12-31 22:00", "2027-01-01 21:59:59"),
])
def test_next_run(expr, after, expected):
    assert next_elapse(expr, utc(after), BUCHAREST) == utc(expected)


def test_an_hour_skipped_by_the_clocks_is_skipped():
    """On 29 March 2026 Bucharest goes from 03:00 straight to 04:00."""
    assert next_elapse("03:30", utc("2026-03-28 22:00"), BUCHAREST) \
        == utc("2026-03-30 00:30")


def test_the_repeated_hour_runs_from_what_the_clock_reads():
    """On 25 October 2026, 03:00 to 04:00 happens twice: 00:00 and 01:00 UTC."""
    first, second = utc("2026-10-25 00:10"), utc("2026-10-25 01:10")
    assert next_elapse("*:00/15", first, BUCHAREST) == utc("2026-10-25 00:15")
    assert next_elapse("*:00/15", second, BUCHAREST) == utc("2026-10-25 01:15")


@pytest.mark.parametrize("expr", [
    "", "03", "1:2:3:4", "25:00", "*:60", "5..2:00", "*:0/0", "a:00", "-1:00",
    "*:1_0", "2026-01-01 03:30",
])
def test_what_it_cannot_read_is_an_error(expr):
    with pytest.raises(ValueError):
        parse(expr)


@pytest.mark.skipif(not shutil.which("systemd-analyze"),
                    reason="needs systemd-analyze to compare with")
@pytest.mark.parametrize("expr", SUPPORTED)
def test_same_answer_as_systemd(expr):
    """Around ordinary moments and around both clock changes."""
    moments = [utc("2026-01-31 21:59:59"), utc("2026-09-08 07:00")]
    for change in ("2026-03-29 01:00", "2026-10-25 01:00"):
        moments += [utc(change) + timedelta(minutes=10 * i + 3)
                    for i in range(-15, 16)]
    for moment in moments:
        assert next_elapse(expr, moment, BUCHAREST) \
            == systemd_answer(expr, moment), f"after {moment}"


def systemd_answer(expr: str, after: datetime) -> datetime:
    out = subprocess.run(
        ["systemd-analyze", "calendar", f"--base-time={after:%F %T} UTC", expr],
        capture_output=True, text=True, check=True,
        env={"TZ": "Europe/Bucharest", "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    ).stdout
    return utc(re.search(r"\(in UTC\): \w+ (\S+ \S+) UTC", out)[1])
