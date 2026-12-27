"""Tell a person when a job breaks, once, and once more when it works again.

The rules, per step of a unit:

* A daily job alerts on its first failure. Tomorrow is too late.
* A frequent job alerts after three failures in a row over at least fifteen
  minutes. A job that runs every minute fails three times in one Wi-Fi drop.
* A job that has not finished for three slots alerts too. That is what a hang
  looks like, and a hang never reports a failure.

What has been said is kept on disk, so a restart does not repeat it. Messages
that cannot be sent wait and go out together. Sending happens on its own
thread, because a DNS lookup without a network can hang for a long time.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

from .files import write_text
from .oncalendar import next_of
from .runner import Report
from .units import Unit

log = logging.getLogger(__name__)

DAILY_GAP = timedelta(hours=12)     # slots this far apart: a "daily" job
FAILURES_IN_A_ROW = 3
MIN_TROUBLE = timedelta(minutes=15)
LATE_SLOTS = 3
LATE = "(no finished run)"
CHECK_EVERY = timedelta(minutes=1)
MAX_RETRY = timedelta(minutes=15)
MAX_WAITING = 40


class Alerts:
    """The scheduler calls finished() after each run and check() on each tick.
    Neither blocks and neither raises: a bug here must not stop the jobs."""

    def __init__(self, path: Path, send: Callable[[str, str], bool],
                 zone: ZoneInfo, now: datetime):
        self.path, self.send, self.zone = path, send, zone
        self.started = now          # slots before this were not the job's fault
        self.state = _load(path)
        self._next_check = now
        self._next_send = now
        self._failed_sends = 0
        self._sender: threading.Thread | None = None
        self._sending: list[list[str]] = []
        self._sent_ok = False

    def finished(self, report: Report) -> None:
        try:
            self._judge(report)
        except Exception:
            log.exception("alert rules failed")

    def check(self, units: Iterable[Unit], now: datetime) -> None:
        if now < self._next_check:
            return
        self._next_check = now + CHECK_EVERY
        try:
            for unit in units:
                self._check_late(unit, now)
            self._deliver(now)
        except Exception:
            log.exception("alert check failed")

    # The rules

    def _judge(self, report: Report) -> None:
        unit, ended = report.unit, report.ended
        entry = self._entry(unit)
        troubles = entry["troubles"]
        labels = {i: f"step {i + 1} ({_short(step)})"
                  for i, step in enumerate(unit.steps)}
        # A step that was edited or removed cannot recover, so forget it.
        for label in set(troubles) - set(labels.values()) - {LATE}:
            del troubles[label]

        entry["last_end"] = ended.isoformat()
        results = {labels[i]: why for i, why in report.steps.items()}
        results[LATE] = None        # it failed or it worked, but it finished

        broken, fixed = [], []
        for label, why in results.items():
            if why is None:
                trouble = troubles.pop(label, None)
                if trouble and trouble["told"]:
                    fixed.append(f"{label}: was failing since "
                                 f"{self._clock(trouble['since'])}")
                continue
            trouble = troubles.setdefault(
                label, {"count": 0, "since": ended.isoformat(), "told": False})
            trouble["count"] += 1
            if not trouble["told"] and self._serious(unit, trouble, ended):
                trouble["told"] = True
                broken.append(f"{label}: {why}, {trouble['count']} time(s) "
                              f"since {self._clock(trouble['since'])}")
        if broken:
            self._say(f"{unit.name} is failing", broken)
        if fixed:
            self._say(f"{unit.name} works again", fixed)
        self._save()

    def _serious(self, unit: Unit, trouble: dict, now: datetime) -> bool:
        first = next_of(unit.calendars, now, self.zone)
        second = next_of(unit.calendars, first, self.zone)
        if second - first >= DAILY_GAP:
            return True
        lasted = now - datetime.fromisoformat(trouble["since"])
        return trouble["count"] >= FAILURES_IN_A_ROW and lasted >= MIN_TROUBLE

    def _check_late(self, unit: Unit, now: datetime) -> None:
        entry = self._entry(unit)
        if any(trouble["told"] for trouble in entry["troubles"].values()):
            return                  # already reported, one message is enough
        since = self.started
        if "last_end" in entry:
            since = max(since, datetime.fromisoformat(entry["last_end"]))
        limit = since
        for _ in range(LATE_SLOTS):
            limit = next_of(unit.calendars, limit, self.zone)
        # The run that took the last slot may still be going.
        limit += timedelta(seconds=unit.jitter + (unit.timeout or 0))
        if now > limit:
            entry["troubles"][LATE] = {
                "count": 1, "since": since.isoformat(), "told": True}
            self._say(f"{unit.name} has stopped finishing",
                      [f"no finished run since {self._clock(since.isoformat())}"])
            self._save()

    # Delivery

    def _say(self, title: str, lines: list[str]) -> None:
        log.warning("ALERT %s: %s", title, "; ".join(lines))
        self.state["waiting"].append([title, "\n".join(lines)])
        del self.state["waiting"][:-MAX_WAITING]

    def _deliver(self, now: datetime) -> None:
        """Send everything waiting as one message. Jobs that fail together
        usually share a cause, and forty messages would bury the useful one."""
        if self._sender:
            if self._sender.is_alive():
                return
            self._sender = None
            self._after_send(now)
        waiting = list(self.state["waiting"])
        if not waiting or now < self._next_send:
            return
        title, body = waiting[0]
        if len(waiting) > 1:
            title = f"{len(waiting)} alerts"
            body = "\n\n".join(f"{t}\n{b}" for t, b in waiting)
        self._sending, self._sent_ok = waiting, False

        def work() -> None:
            self._sent_ok = self.send(title, body)

        self._sender = threading.Thread(target=work, name="alerts", daemon=True)
        self._sender.start()

    def _after_send(self, now: datetime) -> None:
        if self._sent_ok:
            self.state["waiting"] = [message for message in self.state["waiting"]
                                     if message not in self._sending]
            self._failed_sends = 0
            self._save()
        else:                       # try again after 1, 2, 4, 8, then 15 minutes
            wait = CHECK_EVERY * 2 ** min(self._failed_sends, 10)
            self._failed_sends += 1
            self._next_send = now + min(wait, MAX_RETRY)

    def _entry(self, unit: Unit) -> dict:
        return self.state["units"].setdefault(unit.name, {"troubles": {}})

    def _clock(self, iso: str) -> str:
        return f"{datetime.fromisoformat(iso).astimezone(self.zone):%d %b %H:%M}"

    def _save(self) -> None:
        write_text(self.path, json.dumps(self.state, indent=1))


def _short(step) -> str:
    text = str(step)
    return text if len(text) <= 60 else text[:59] + "…"


def _load(path: Path) -> dict:
    try:
        state = json.loads(path.read_text())
        return {"units": dict(state["units"]), "waiting": list(state["waiting"])}
    except FileNotFoundError:
        pass
    except (ValueError, KeyError, TypeError):
        log.warning("%s is damaged, starting without it", path)
    return {"units": {}, "waiting": []}
