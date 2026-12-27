import threading
import time
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from helpers import NOON, make_unit, shell

from pocket_timers.alerts import Alerts
from pocket_timers.runner import Report

UTC = ZoneInfo("UTC")
MINUTE = timedelta(minutes=1)
BAD = "exited with code 1"


class Phone:
    def __init__(self, path):
        self.path, self.online, self.messages = path, True, []
        self.restart(NOON)

    def restart(self, now):
        self.alerts = Alerts(self.path, self.send, UTC, now)

    def send(self, title, body):
        if self.online:
            self.messages.append((title, body))
        return self.online

    def ran(self, unit, at, *results):
        self.alerts.finished(Report(unit, dict(enumerate(results)), at))

    def check(self, at, *units):
        self.alerts.check(units, at)
        if self.alerts._sender:
            self.alerts._sender.join(5)

    @property
    def titles(self):
        return [title for title, _ in self.messages]


@pytest.fixture
def phone(tmp_path):
    return Phone(tmp_path / "alerts.json")


def test_a_daily_job_alerts_on_its_first_failure(phone):
    phone.ran(make_unit(name="backup", calendar="03:30"), NOON, BAD)
    phone.check(NOON)
    assert phone.titles == ["backup is failing"]


def test_a_frequent_job_needs_three_in_a_row(phone):
    unit = make_unit(name="fetch", calendar="*:00/15")
    for i, result in enumerate([BAD, BAD, None, BAD, BAD, BAD, BAD, None, None]):
        phone.ran(unit, NOON + 15 * i * MINUTE, result)
        phone.check(NOON + 15 * i * MINUTE, unit)
        if i == 4:
            assert phone.titles == []
    assert phone.titles == ["fetch is failing", "fetch works again"]


def test_a_minutely_job_must_fail_for_fifteen_minutes(phone):
    unit = make_unit(calendar="*:*:00")
    for i in range(20):
        phone.ran(unit, NOON + i * MINUTE, BAD)
        phone.check(NOON + i * MINUTE, unit)
        assert bool(phone.messages) == (i >= 15), f"minute {i}"
    assert len(phone.messages) == 1


def test_only_the_broken_step_is_named(phone):
    unit = make_unit(shell("one", may_fail=True), shell("two", may_fail=True),
                     calendar="03:30")
    phone.ran(unit, NOON, None, BAD)
    phone.check(NOON)
    body = phone.messages[0][1]
    assert "step 2" in body and "two" in body and "step 1" not in body


def test_a_job_that_hangs_is_reported_and_so_is_its_return(phone):
    unit = make_unit(name="stuck", timeout=600)
    for minutes in range(0, 200, 5):
        phone.check(NOON + minutes * MINUTE, unit)
        # Slots 12:15, 12:30 and 12:45, then the last run's ten minutes.
        assert bool(phone.messages) == (minutes > 55), minutes
    phone.ran(unit, NOON + 200 * MINUTE, None)
    phone.check(NOON + 201 * MINUTE, unit)
    assert phone.titles == ["stuck has stopped finishing", "stuck works again"]


def test_time_the_scheduler_was_off_does_not_count(phone):
    unit = make_unit()
    phone.ran(unit, NOON, None)
    later = NOON + timedelta(days=3)
    phone.restart(later)
    phone.check(later + MINUTE, unit)
    assert phone.titles == []


def test_messages_wait_for_the_network_and_go_out_together(phone):
    phone.online = False
    daily = [make_unit(name=name, calendar="03:30") for name in ("a", "b")]
    for unit in daily:
        phone.ran(unit, NOON, BAD)
    phone.check(NOON)
    phone.check(NOON + MINUTE)
    phone.restart(NOON + 2 * MINUTE)
    phone.online = True
    phone.check(NOON + 2 * MINUTE)
    phone.check(NOON + 3 * MINUTE)
    assert phone.titles == ["2 alerts"]
    assert "a is failing" in phone.messages[0][1]
    assert "b is failing" in phone.messages[0][1]
    phone.ran(daily[0], NOON + timedelta(days=1), BAD)      # still the same one
    phone.check(NOON + timedelta(days=1))
    assert len(phone.messages) == 1


def test_retries_slow_down(phone):
    phone.online, tries = False, []
    phone.alerts.send = lambda title, body: tries.append(1) and False
    phone.ran(make_unit(calendar="03:30"), NOON, BAD)
    for minute in range(60):
        phone.check(NOON + minute * MINUTE)
    assert 5 <= len(tries) <= 9


def test_an_edited_step_does_not_stay_broken(phone):
    phone.ran(make_unit(shell("old"), calendar="03:30"), NOON, BAD)
    phone.ran(make_unit(shell("new"), calendar="03:30"), NOON + MINUTE, None)
    assert phone.alerts.state["units"]["job"]["troubles"] == {}


def test_a_slow_send_does_not_block_the_scheduler(phone):
    release = threading.Event()
    phone.alerts.send = lambda title, body: release.wait(5)
    phone.ran(make_unit(calendar="03:30"), NOON, BAD)
    began = time.monotonic()
    phone.alerts.check([], NOON)
    assert time.monotonic() - began < 1
    release.set()


def test_errors_and_damaged_files_stay_inside(phone):
    phone.alerts.finished(None)
    phone.alerts.check([None], NOON)
    phone.path.write_text("{half a fi")
    phone.restart(NOON)
    assert phone.alerts.state == {"units": {}, "waiting": []}
