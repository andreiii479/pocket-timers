"""Run one unit's commands, and be able to stop them.

A oneshot unit runs its ExecStart= lines in order under one shared time limit.
The first failure abandons the lines after it, unless that line starts with
`-`, exactly as systemd does it.
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .telegram import SECRET_VARIABLES
from .units import Step, Unit

log = logging.getLogger(__name__)

TIMED_OUT = "ran out of time (TimeoutStartSec=)"


@dataclass
class Report:
    """What one run did. `steps` maps the index of each step that was reached
    to why it failed, or to None if it worked."""
    unit: Unit
    steps: dict[int, str | None] = field(default_factory=dict)
    ended: datetime | None = None

    @property
    def complete(self) -> bool:
        """The run got to its end. A failed `-` step does not count against it."""
        return len(self.steps) == len(self.unit.steps) and all(
            why is None or self.unit.steps[i].may_fail
            for i, why in self.steps.items())

    def __str__(self) -> str:
        failed = sum(why is not None for why in self.steps.values())
        if not self.complete:
            return "FAILED"
        return f"done, {failed} step(s) failed" if failed else "ok"


class Runner:
    """Runs units, each on the caller's thread, and stops them all at once."""

    def __init__(self, kill_after: float = 10.0):
        self.kill_after = kill_after
        self._lock = threading.Lock()
        self._live: set[subprocess.Popen] = set()
        self._stopping = False

    def run(self, unit: Unit) -> Report:
        report = Report(unit)
        started = time.monotonic()
        for i, step in enumerate(unit.steps):
            left = None if unit.timeout is None \
                else unit.timeout - (time.monotonic() - started)
            why = self._run_step(unit, step, left)
            report.steps[i] = why
            if why is not None:
                log.warning("%s: step %d of %d %s", unit.name, i + 1,
                            len(unit.steps), why)
                if self._stopping or not step.may_fail or why == TIMED_OUT:
                    break
        report.ended = datetime.now(timezone.utc)
        return report

    def stop(self) -> None:
        """End every running step, and let no new one start."""
        with self._lock:
            self._stopping = True
            live = list(self._live)
        for process in live:
            _signal_group(process, signal.SIGTERM)
        deadline = time.monotonic() + self.kill_after
        for process in live:
            self._wait_then_kill(process, deadline)

    def _run_step(self, unit: Unit, step: Step, left: float | None
                  ) -> str | None:
        if left is not None and left <= 0:
            return TIMED_OUT
        try:
            # Starting and recording a process is one action under the lock.
            # Otherwise stop() could look between the two and miss it.
            with self._lock:
                if self._stopping:
                    return "was not started: stopping"
                process = subprocess.Popen(
                    step.argv, cwd=unit.workdir, env=child_env(unit),
                    stdin=subprocess.DEVNULL, start_new_session=True)
                self._live.add(process)
        except OSError as e:
            return f"could not start: {e}"
        try:
            code = process.wait(timeout=left)
        except subprocess.TimeoutExpired:
            _signal_group(process, signal.SIGTERM)
            self._wait_then_kill(process, time.monotonic() + self.kill_after)
            return TIMED_OUT
        finally:
            with self._lock:
                self._live.discard(process)
        return f"exited with code {code}" if code else None

    @staticmethod
    def _wait_then_kill(process: subprocess.Popen, deadline: float) -> None:
        try:
            process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        _signal_group(process, signal.SIGKILL)
        process.wait()


def child_env(unit: Unit) -> dict[str, str]:
    """Our environment plus the unit's own, without the Telegram token: the
    jobs have no use for it, and one that prints its environment would leak it."""
    ours = {k: v for k, v in os.environ.items() if k not in SECRET_VARIABLES}
    return {**ours, **unit.env}


def _signal_group(process: subprocess.Popen, sig: signal.Signals) -> None:
    """Signal the process and everything it started. start_new_session=True
    made it the leader of its own group, so its pid is also the group's id."""
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass
