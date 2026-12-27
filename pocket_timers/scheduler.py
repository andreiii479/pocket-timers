"""Decide what to run, and when.

One loop looks at the clock about once a second. Each unit that is due runs on
its own thread, so a slow job never delays another. A unit never runs twice at
once: its next slot is worked out only when the current run has ended, so any
slot that passed in the meantime is skipped, not queued.
"""
from __future__ import annotations

import json
import logging
import queue
import random
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .alerts import Alerts
from .files import write_text
from .oncalendar import next_of
from .runner import Report, Runner
from .units import Unit

log = logging.getLogger(__name__)

TICK = 1.0                          # longest sleep, in seconds
MAX_MEMORY_WAIT = timedelta(hours=3)


class Scheduler:
    def __init__(self, units: list[Unit], zone: ZoneInfo, runner: Runner,
                 state_path: Path, alerts: Alerts | None = None,
                 min_free_mb: float = 0):
        self.units = {unit.name: unit for unit in units}
        self.zone, self.runner, self.alerts = zone, runner, alerts
        self.state_path, self.min_free_mb = state_path, min_free_mb
        self.last_runs = _load(state_path)
        self._due: dict[str, datetime] = {}         # units not running now
        self._threads: dict[str, threading.Thread] = {}
        self._reports: queue.SimpleQueue[Report] = queue.SimpleQueue()
        self._waiting: dict[str, str] = {}          # why a unit is held back

    def run_until(self, stop: threading.Event) -> None:
        self.plan(datetime.now(timezone.utc))
        while not stop.is_set():
            self.tick(datetime.now(timezone.utc))
            stop.wait(self._sleep(datetime.now(timezone.utc)))
        self.runner.stop()
        for name, thread in self._threads.items():
            thread.join(timeout=self.runner.kill_after + 5)
            log.info("%s: interrupted", name)

    def plan(self, now: datetime) -> None:
        """Set every unit's first run. A Persistent= unit that missed a slot
        while the scheduler was off is due immediately."""
        for name, unit in self.units.items():
            slot = next_of(unit.calendars, now, self.zone)
            if unit.persistent and name in self.last_runs:
                missed = next_of(unit.calendars, self.last_runs[name], self.zone)
                slot = now if missed <= now else slot
            self._due[name] = slot + _jitter(unit)

    def tick(self, now: datetime) -> None:
        """One look at the clock: collect what finished, start what is due."""
        while not self._reports.empty():
            self._finish(self._reports.get())
        if self.alerts:
            self.alerts.check(self.units.values(), now)
        for name in sorted(self._due, key=self._due.get):
            if self._due[name] > now:
                break
            unit = self.units[name]
            if unit.alone and self._held_back(unit, now):
                continue
            del self._due[name]
            self._start(unit)

    def _start(self, unit: Unit) -> None:
        log.info("%s: running", unit.name)
        thread = threading.Thread(target=self._work, args=(unit,),
                                  name=unit.name, daemon=True)
        self._threads[unit.name] = thread
        thread.start()

    def _work(self, unit: Unit) -> None:
        """Runs on the unit's own thread. It must always hand back a report: a
        unit without one would count as running for ever and never start again."""
        try:
            report = self.runner.run(unit)
        except Exception as e:
            log.exception("%s: unexpected error", unit.name)
            report = Report(unit, {0: f"unexpected error: {e!r}"},
                            datetime.now(timezone.utc))
        self._reports.put(report)

    def _finish(self, report: Report) -> None:
        unit = report.unit
        del self._threads[unit.name]
        log.info("%s: %s", unit.name, report)
        if report.complete:
            self.last_runs[unit.name] = report.ended
            _save(self.state_path, self.last_runs)
        if self.alerts:
            self.alerts.finished(report)
        self._due[unit.name] = \
            next_of(unit.calendars, report.ended, self.zone) + _jitter(unit)

    def _held_back(self, unit: Unit, now: datetime) -> bool:
        """X-Alone=yes units run one at a time and wait for free memory. After
        MAX_MEMORY_WAIT the memory rule is dropped, but never the queue."""
        why = ""
        busy = [n for n in self._threads if self.units[n].alone]
        free = free_mb()
        if busy:
            why = f"waiting for {busy[0]}"
        elif free is not None and free < self.min_free_mb \
                and now - self._due[unit.name] < MAX_MEMORY_WAIT:
            why = "waiting for free memory"
        if why and self._waiting.get(unit.name) != why:
            log.info("%s: %s", unit.name, why)
        self._waiting[unit.name] = why
        return bool(why)

    def _sleep(self, now: datetime) -> float:
        soonest = min(((at - now).total_seconds() for name, at
                       in self._due.items() if not self._waiting.get(name)),
                      default=TICK)
        return min(TICK, max(0.05, soonest))


def _jitter(unit: Unit) -> timedelta:
    return timedelta(seconds=random.uniform(0, unit.jitter))


def free_mb() -> float | None:
    """Memory that can still be used, or None where Linux does not say."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _load(path: Path) -> dict[str, datetime]:
    try:
        return {name: datetime.fromisoformat(at)
                for name, at in json.loads(path.read_text()).items()}
    except FileNotFoundError:
        return {}
    except (ValueError, AttributeError, TypeError):
        log.warning("%s is damaged, starting without it", path)
        return {}


def _save(path: Path, last_runs: dict[str, datetime]) -> None:
    write_text(path, json.dumps(
        {name: at.isoformat() for name, at in sorted(last_runs.items())},
        indent=1))
