"""Read .timer and .service files into Unit objects.

A setting that would change what runs, or when, and is not supported makes the
unit an error instead of being dropped. Settings that only limit or decorate a
job (Nice=, MemoryMax=, After= ...) are ignored, and listed in Unit.ignored.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .oncalendar import parse


class UnitError(ValueError):
    """This unit cannot be run faithfully here, and why."""


@dataclass(frozen=True)
class Step:
    """One ExecStart= line."""
    argv: tuple[str, ...]
    may_fail: bool = False          # the `-` prefix: carry on if it fails

    def __str__(self) -> str:
        return shlex.join(self.argv)


@dataclass(frozen=True)
class Unit:
    name: str
    calendars: tuple[str, ...]
    steps: tuple[Step, ...]
    workdir: Path = field(default_factory=Path.home)
    env: dict[str, str] = field(default_factory=dict)
    timeout: float | None = None    # seconds for all steps together
    jitter: float = 0.0             # RandomizedDelaySec=
    persistent: bool = False        # run once at start if a slot was missed
    alone: bool = False             # X-Alone=: never beside another such unit
    ignored: tuple[str, ...] = ()


SUPPORTED = {
    "Timer": {"OnCalendar", "Persistent", "RandomizedDelaySec", "Unit"},
    "Service": {"Type", "ExecStart", "WorkingDirectory", "Environment",
                "TimeoutStartSec", "X-Alone"},
}
REFUSED = {
    "Timer": {"OnActiveSec", "OnBootSec", "OnStartupSec", "OnUnitActiveSec",
              "OnUnitInactiveSec"},
    "Service": {"EnvironmentFile", "ExecStartPre", "ExecStartPost",
                "ExecCondition", "User", "Group", "DynamicUser",
                "RootDirectory", "RootImage"},
}
SPAN_UNITS = {
    1: ("", "s", "sec", "second", "seconds"),
    60: ("m", "min", "minute", "minutes"),
    3600: ("h", "hr", "hour", "hours"),
    86400: ("d", "day", "days"),
}
SECONDS = {name: size for size, names in SPAN_UNITS.items() for name in names}


def load_units(folder: Path) -> tuple[list[Unit], dict[str, str]]:
    """Every usable timer in `folder`, and why each unusable one was refused."""
    units, refused = [], {}
    for timer in sorted(folder.glob("*.timer")):
        try:
            units.append(load_unit(timer))
        except (UnitError, OSError) as e:
            refused[timer.stem] = str(e)
    return units, refused


def load_unit(timer_path: Path) -> Unit:
    timer = read_settings(timer_path)
    service_name = _last(timer, "Timer", "Unit", f"{timer_path.stem}.service")
    service_path = timer_path.with_name(service_name)
    if not service_path.exists():
        raise UnitError(f"{service_name} does not exist")
    service = read_settings(service_path)
    for path, settings in ((timer_path, timer), (service_path, service)):
        _refuse_unsupported(path, settings)

    calendars = tuple(timer.get("Timer", {}).get("OnCalendar", []))
    if not calendars:
        raise UnitError("no OnCalendar= line")
    try:
        for expr in calendars:
            parse(expr)
    except ValueError as e:
        raise UnitError(str(e)) from None

    kind = _last(service, "Service", "Type", "simple")
    if kind not in ("oneshot", "simple", "exec"):
        raise UnitError(f"Type={kind} is not supported")
    steps = tuple(_step(line) for line in
                  service.get("Service", {}).get("ExecStart", []))
    if not steps:
        raise UnitError("no ExecStart= line")
    if len(steps) > 1 and kind != "oneshot":
        raise UnitError("several ExecStart= lines need Type=oneshot")

    return Unit(
        name=timer_path.stem,
        calendars=calendars,
        steps=steps,
        workdir=_workdir(_last(service, "Service", "WorkingDirectory", "~")),
        env=_environment(service.get("Service", {}).get("Environment", [])),
        # For other types systemd's limit covers only starting up, not the run.
        timeout=(parse_span(_last(service, "Service", "TimeoutStartSec", "0"))
                 or None) if kind == "oneshot" else None,
        jitter=parse_span(_last(timer, "Timer", "RandomizedDelaySec", "0")) or 0,
        persistent=_yes(_last(timer, "Timer", "Persistent", "no")),
        alone=_yes(_last(service, "Service", "X-Alone", "no")),
        ignored=_ignored(timer) + _ignored(service),
    )


def read_settings(path: Path) -> dict[str, dict[str, list[str]]]:
    """{section: {setting: [values]}}, as systemd reads a unit file: a line
    ending in a backslash continues, and an empty value clears earlier ones."""
    settings: dict[str, dict[str, list[str]]] = {}
    section, pending = "", ""
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.endswith("\\"):
            pending += line[:-1].strip() + " "
            continue
        line, pending = pending + line, ""
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        key, equals, value = line.partition("=")
        if not equals:
            raise UnitError(f"{path.name}: cannot read the line {line!r}")
        values = settings.setdefault(section, {}).setdefault(key.strip(), [])
        if value.strip():
            values.append(value.strip())
        else:
            values.clear()
    return settings


def parse_span(text: str) -> float | None:
    """Seconds in a systemd time span such as `90`, `15min` or `1h 30min`.
    None for `infinity`."""
    if text.strip() == "infinity":
        return None
    pieces = re.findall(r"([0-9.]+)\s*([a-z]*)", text)
    leftover = re.sub(r"([0-9.]+)\s*([a-z]*)", "", text).strip()
    try:
        if not pieces or leftover:
            raise ValueError
        return sum(float(n) * SECONDS[unit] for n, unit in pieces)
    except (ValueError, KeyError):
        raise UnitError(f"cannot read the time span {text!r}") from None


def _step(line: str) -> Step:
    command = line.lstrip("-:")
    may_fail = "-" in line[:len(line) - len(command)]
    if command[:1] in ("@", "+", "!", "|"):
        raise UnitError(f"the {command[0]!r} prefix is not supported: {line}")
    argv = _split(command)
    if not argv:
        raise UnitError(f"empty command: ExecStart={line}")
    for word in argv:
        # systemd would replace these with something else before running it.
        if re.search(r"%(?!%)|\$\$|\$\{", word.replace("%%", "")) \
                or re.fullmatch(r"\$\w+", word):
            raise UnitError(f"variables and % codes are not supported in "
                            f"ExecStart: {word}")
    return Step(tuple(word.replace("%%", "%") for word in argv), may_fail)


def _environment(lines: list[str]) -> dict[str, str]:
    """One line may hold several assignments: A=1 "B=two words"."""
    env = {}
    for word in (word for line in lines for word in _split(line)):
        name, equals, value = word.partition("=")
        if not equals:
            raise UnitError(f"cannot read Environment={word}")
        env[name] = value
    return env


def _split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError as e:
        raise UnitError(f"{e}: {text}") from None


def _workdir(text: str) -> Path:
    path = Path(text).expanduser()
    if not path.is_absolute() or "%" in text:
        raise UnitError(f"WorkingDirectory={text} must be a full path")
    return path


def _refuse_unsupported(path: Path, settings) -> None:
    if "@" in path.name:
        raise UnitError("template units (name@.timer) are not supported")
    if path.with_name(path.name + ".d").exists():
        raise UnitError(f"the override folder {path.name}.d is not supported")
    for section, names in REFUSED.items():
        for name in settings.get(section, {}):
            if name in names:
                raise UnitError(f"{name}= is not supported")


def _ignored(settings) -> tuple[str, ...]:
    return tuple(
        name for section, values in settings.items() if section != "Install"
        for name in values
        if name not in SUPPORTED.get(section, ())
        and name not in ("Description", "Documentation"))


def _last(settings, section: str, name: str, default: str) -> str:
    values = settings.get(section, {}).get(name)
    return values[-1] if values else default


def _yes(text: str) -> bool:
    return text.lower() in ("1", "yes", "true", "on")
