"""Most of these pass the time in by hand, so nothing waits for a real clock."""
import json
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from helpers import NOON, make_unit, shell

from pocket_timers import scheduler as module
from pocket_timers.runner import Report, Runner
from pocket_timers.scheduler import MAX_MEMORY_WAIT, Scheduler

UTC = ZoneInfo("UTC")
MINUTE = timedelta(minutes=1)


class FakeRunner:
    """Units "run" until the test calls finish()."""
    kill_after = 0

    def __init__(self):
        self.started, self.finish_events, self.times = [], {}, {}

    def run(self, unit):
        event = self.finish_events[unit.name] = threading.Event()
        self.started.append(unit.name)
        event.wait(5)
        ended, why = self.times[unit.name]
        return Report(unit, {i: why for i in range(len(unit.steps))}, ended)

    def stop(self):
        for event in self.finish_events.values():
            event.set()


@pytest.fixture
def clockwork(tmp_path):
    class Clockwork:
        def __init__(self):
            self.runner = FakeRunner()

        def plan(self, *units, now=NOON, **settings):
            self.scheduler = Scheduler(list(units), UTC, self.runner,
                                       tmp_path / "state.json", **settings)
            self.scheduler.plan(now)

        def tick(self, now):
            """One tick; returns the units it started."""
            before = len(self.runner.started)
            running = len(self.scheduler._threads)
            self.scheduler.tick(now)
            expected = before + len(self.scheduler._threads) - running
            while len(self.runner.started) < expected:
                pass
            return self.runner.started[before:]

        def finish(self, name, at, why=None):
            self.runner.times[name] = (at, why)
            thread = self.scheduler._threads[name]
            self.runner.finish_events[name].set()
            thread.join(5)
            self.scheduler._finish(self.scheduler._reports.get())

    return Clockwork()


def test_a_unit_starts_at_its_slot_and_not_before(clockwork):
    clockwork.plan(make_unit())
    assert clockwork.tick(NOON + 14 * MINUTE) == []
    assert clockwork.tick(NOON + 15 * MINUTE) == ["job"]


def test_slots_that_pass_during_a_run_are_skipped(clockwork):
    clockwork.plan(make_unit())
    clockwork.tick(NOON + 15 * MINUTE)
    assert clockwork.tick(NOON + 30 * MINUTE) == []
    clockwork.finish("job", NOON + 40 * MINUTE)
    assert clockwork.tick(NOON + 41 * MINUTE) == []
    assert clockwork.tick(NOON + 45 * MINUTE) == ["job"]


def test_a_slow_unit_does_not_delay_another(clockwork):
    clockwork.plan(make_unit(name="slow"),
                   make_unit(name="quick", calendar="*:00/5"))
    clockwork.tick(NOON + 5 * MINUTE)
    clockwork.finish("quick", NOON + 5 * MINUTE)
    assert set(clockwork.tick(NOON + 15 * MINUTE)) == {"slow", "quick"}


def test_only_persistent_units_catch_up(clockwork, tmp_path):
    yesterday = (NOON - timedelta(days=1)).isoformat()
    (tmp_path / "state.json").write_text(
        json.dumps({"keen": yesterday, "calm": yesterday}))
    clockwork.plan(make_unit(name="keen", calendar="03:30", persistent=True),
                   make_unit(name="calm", calendar="03:30"),
                   make_unit(name="new", calendar="03:30", persistent=True))
    assert clockwork.tick(NOON) == ["keen"]


def test_only_a_complete_run_is_remembered(clockwork, tmp_path):
    clockwork.plan(make_unit(name="good"), make_unit(name="bad"))
    clockwork.tick(NOON + 15 * MINUTE)
    clockwork.finish("good", NOON + 16 * MINUTE)
    clockwork.finish("bad", NOON + 16 * MINUTE, "exited with code 1")
    assert set(json.loads((tmp_path / "state.json").read_text())) == {"good"}


def test_a_damaged_state_file_is_ignored(clockwork, tmp_path):
    (tmp_path / "state.json").write_text("{half a fi")
    clockwork.plan(make_unit())
    assert clockwork.tick(NOON + 15 * MINUTE) == ["job"]


def test_heavy_units_take_turns(clockwork):
    clockwork.plan(make_unit(name="a", alone=True),
                   make_unit(name="b", alone=True), make_unit(name="light"))
    first = clockwork.tick(NOON + 15 * MINUTE)
    heavy = next(name for name in first if name != "light")
    assert len(first) == 2 and "light" in first
    clockwork.finish(heavy, NOON + 20 * MINUTE)
    assert clockwork.tick(NOON + 20 * MINUTE) == [{"a": "b", "b": "a"}[heavy]]


def test_a_heavy_unit_waits_for_memory_but_not_for_ever(clockwork, monkeypatch):
    monkeypatch.setattr(module, "free_mb", lambda: 100)
    clockwork.plan(make_unit(alone=True), min_free_mb=500)
    slot = NOON + 15 * MINUTE
    assert clockwork.tick(slot) == []
    assert clockwork.tick(slot + MAX_MEMORY_WAIT - MINUTE) == []
    assert clockwork.tick(slot + MAX_MEMORY_WAIT) == ["job"]


def test_a_bug_in_a_run_does_not_lose_the_unit(clockwork, monkeypatch):
    clockwork.plan(make_unit())
    monkeypatch.setattr(clockwork.runner, "run", lambda unit: 1 / 0)
    clockwork.scheduler.tick(NOON + 15 * MINUTE)
    clockwork.scheduler._threads["job"].join(5)
    clockwork.scheduler.tick(NOON + 16 * MINUTE)
    assert "job" in clockwork.scheduler._due


def test_the_real_loop_runs_jobs_and_stops(tmp_path):
    units = [make_unit(shell("echo x >> out"), name="fast",
                       calendar="*:*:*", workdir=tmp_path),
             make_unit(shell("touch long; sleep 60"), name="long",
                       calendar="*:*:*", workdir=tmp_path)]
    stop = threading.Event()
    threading.Timer(3.5, stop.set).start()
    began = datetime.now(timezone.utc)
    Scheduler(units, UTC, Runner(), tmp_path / "state.json").run_until(stop)
    assert datetime.now(timezone.utc) - began < timedelta(seconds=8)
    assert 2 <= (tmp_path / "out").read_text().count("x") <= 4
    assert (tmp_path / "long").exists()
