from datetime import datetime, timezone
from pathlib import Path

from pocket_timers.units import Step, Unit

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def shell(command: str, may_fail: bool = False) -> Step:
    return Step(("/bin/sh", "-c", command), may_fail)


def make_unit(*steps: Step, name: str = "job", calendar: str = "*:00/15",
              workdir: Path = Path("/"), **settings) -> Unit:
    return Unit(name, (calendar,), steps or (Step(("/bin/true",)),),
                workdir, **settings)
