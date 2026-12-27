"""The command line: list, run, start and test-alert."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .alerts import Alerts
from .files import only_one
from .oncalendar import next_of
from .runner import Runner
from .scheduler import Scheduler
from .telegram import CHAT_VARIABLE, TOKEN_VARIABLE, Telegram
from .units import Unit, load_units

log = logging.getLogger("pocket_timers")


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    if args.command == "test-alert":
        return test_alert()
    if not args.units.is_dir():
        print(f"{args.units} is not a folder", file=sys.stderr)
        return 2
    units, refused = load_units(args.units)
    for name, why in refused.items():
        print(f"{name}: not loaded, {why}", file=sys.stderr)
    if args.command == "start":
        return start(units, args.name)
    zone = args.timezone or local_zone()
    if zone is None:
        print("cannot tell this machine's time zone, pass --timezone "
              "(for example --timezone Europe/Bucharest)", file=sys.stderr)
        return 2
    if args.command == "list":
        show(units, zone)
        return 1 if refused else 0
    return run(units, zone, args.state, args.min_free_mb)


def run(units: list[Unit], zone: ZoneInfo, state: Path, min_free_mb: float
        ) -> int:
    if not units:
        print("no timers to run", file=sys.stderr)
        return 1
    state.mkdir(parents=True, exist_ok=True)
    try:
        with only_one(state / "lock"):
            telegram = Telegram.from_env()
            alerts = Alerts(
                state / "alerts.json",
                # Without Telegram the log is the only place alerts go.
                telegram.send if telegram else lambda title, body: True,
                zone, datetime.now(timezone.utc))
            scheduler = Scheduler(units, zone, Runner(),
                                  state / "last_runs.json", alerts, min_free_mb)
            stop = threading.Event()
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: stop.set())
            log.info("running %d timer(s), time zone %s, alerts to %s",
                     len(units), zone, "Telegram" if telegram else "this log")
            scheduler.run_until(stop)
            log.info("stopped")
    except BlockingIOError:
        print(f"already running with the state folder {state}", file=sys.stderr)
        return 1
    return 0


def start(units: list[Unit], name: str) -> int:
    """Run one unit now, whatever its schedule says."""
    unit = next((u for u in units if u.name == name), None)
    if unit is None:
        print(f"no timer called {name}", file=sys.stderr)
        return 2
    report = Runner().run(unit)
    log.info("%s: %s", name, report)
    return 0 if report.complete else 1


def show(units: list[Unit], zone: ZoneInfo) -> None:
    now = datetime.now(timezone.utc)
    for at, unit in sorted(((next_of(u.calendars, now, zone), u) for u in units),
                           key=lambda pair: pair[0]):
        print(f"{at.astimezone(zone):%Y-%m-%d %H:%M:%S}  {unit.name}")
        for step in unit.steps:
            print(f"    {'(may fail) ' if step.may_fail else ''}{step}")
        if unit.ignored:
            print(f"    ignored settings: {', '.join(unit.ignored)}")


def test_alert() -> int:
    telegram = Telegram.from_env()
    if telegram is None:
        print(f"set {TOKEN_VARIABLE} and {CHAT_VARIABLE} first", file=sys.stderr)
        return 2
    sent = telegram.send("pocket-timers test", "Alerts will arrive here.")
    print("sent" if sent else "not sent, see the reason above")
    return 0 if sent else 1


def local_zone() -> ZoneInfo | None:
    """This machine's time zone by name. A plain UTC offset is not enough: it
    does not know when the clocks change."""
    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        _, found, name = os.path.realpath("/etc/localtime").partition("zoneinfo/")
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise argparse.ArgumentTypeError(f"unknown time zone {name}") from None


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    state_home = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    parser = argparse.ArgumentParser(
        prog="pocket-timers",
        description="Run systemd timer files on machines without systemd.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("run", "run the timers until stopped"),
                       ("list", "show what would run, and when"),
                       ("start", "run one unit now")):
        command = commands.add_parser(name, help=text)
        command.add_argument("units", type=Path,
                             help="folder with .timer and .service files")
        if name == "start":
            command.add_argument("name", help="the timer's name")
        else:
            command.add_argument("--timezone", type=_zone,
                                 help="default: this machine's time zone")
        if name == "run":
            command.add_argument(
                "--state", type=Path,
                default=Path(state_home).expanduser() / "pocket-timers",
                help="folder for the scheduler's own files")
            command.add_argument(
                "--min-free-mb", type=float, default=0,
                help="free memory an X-Alone=yes unit waits for")
    commands.add_parser("test-alert", help="send a test Telegram message")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(main())
