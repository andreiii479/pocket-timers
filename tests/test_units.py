from pathlib import Path

import pytest

from pocket_timers.units import UnitError, load_unit, load_units, parse_span

TIMER = "[Timer]\nOnCalendar=*:00/15\n"
SERVICE = "[Service]\nType=oneshot\nExecStart=/bin/true\n"


@pytest.fixture
def unit(tmp_path):
    """Write one timer and service, and load them."""
    def make(timer=TIMER, service=SERVICE):
        (tmp_path / "job.timer").write_text(timer)
        (tmp_path / "job.service").write_text(service)
        return load_unit(tmp_path / "job.timer")
    return make


def test_a_whole_unit(unit):
    job = unit(
        "[Timer]\nOnCalendar=03:30\nOnCalendar=15:30\n"
        "RandomizedDelaySec=2min\nPersistent=true\n",
        "[Service]\nType=oneshot\nWorkingDirectory=/tmp\n"
        "Environment=A=1 \"B=two words\"\nEnvironment=A=2\n"
        "# a comment\nExecStart=-/bin/one --flag \\\n    'a b'\n"
        "ExecStart=/bin/date +%%Y\nTimeoutStartSec=1h 30min\n"
        "X-Alone=yes\nNice=10\n")
    assert job.calendars == ("03:30", "15:30")
    assert [s.argv for s in job.steps] == [("/bin/one", "--flag", "a b"),
                                           ("/bin/date", "+%Y")]
    assert [s.may_fail for s in job.steps] == [True, False]
    assert job.env == {"A": "2", "B": "two words"}
    assert job.workdir == Path("/tmp")
    assert (job.timeout, job.jitter) == (5400, 120)
    assert job.persistent and job.alone
    assert job.ignored == ("Nice",)


def test_an_empty_value_clears_earlier_ones(unit):
    job = unit(service="[Service]\nExecStart=/bin/old\nExecStart=\n"
                       "ExecStart=/bin/new\n")
    assert [s.argv for s in job.steps] == [("/bin/new",)]


def test_no_time_limit_unless_the_file_sets_one(unit):
    assert unit().timeout is None
    assert unit(service=SERVICE + "TimeoutStartSec=infinity\n").timeout is None
    # For Type=simple systemd's limit is about starting up, not running.
    assert unit(service="[Service]\nExecStart=/bin/true\n"
                        "TimeoutStartSec=5\n").timeout is None


@pytest.mark.parametrize("timer, service, reason", [
    ("[Timer]\nOnBootSec=5min\nOnCalendar=03:30\n", SERVICE, "OnBootSec"),
    ("[Timer]\n", SERVICE, "OnCalendar"),
    ("[Timer]\nOnCalendar=25:00\n", SERVICE, "25"),
    ("[Timer]\nOnCalendar=03:30\nUnit=other.service\n", SERVICE, "other"),
    (TIMER, "[Service]\nType=oneshot\n", "ExecStart"),
    (TIMER, SERVICE + "User=root\n", "User"),
    (TIMER, SERVICE + "EnvironmentFile=/etc/x\n", "EnvironmentFile"),
    (TIMER, "[Service]\nType=notify\nExecStart=/bin/x\n", "notify"),
    (TIMER, "[Service]\nExecStart=/bin/x\nExecStart=/bin/y\n", "oneshot"),
    (TIMER, "[Service]\nExecStart=/bin/x %h\n", "%h"),
    (TIMER, "[Service]\nExecStart=/bin/x ${HOME}\n", "HOME"),
    (TIMER, "[Service]\nExecStart=/bin/x $HOME\n", "HOME"),
    (TIMER, "[Service]\nExecStart=+/bin/x\n", "prefix"),
    (TIMER, "[Service]\nExecStart=/bin/x 'open quote\n", "quot"),
    (TIMER, SERVICE + "WorkingDirectory=somewhere\n", "full path"),
    (TIMER, SERVICE + "TimeoutStartSec=soon\n", "soon"),
])
def test_what_would_run_differently_is_refused(unit, timer, service, reason):
    with pytest.raises(UnitError, match=reason):
        unit(timer, service)


def test_one_bad_unit_does_not_stop_the_others(tmp_path):
    for name, timer in (("good", TIMER), ("bad", "[Timer]\nOnBootSec=1\n")):
        (tmp_path / f"{name}.timer").write_text(timer)
        (tmp_path / f"{name}.service").write_text(SERVICE)
    (tmp_path / "alone.timer").write_text(TIMER)
    units, refused = load_units(tmp_path)
    assert [u.name for u in units] == ["good"]
    assert set(refused) == {"bad", "alone"}


def test_the_examples_load():
    units, refused = load_units(Path(__file__).parent.parent / "examples")
    assert {u.name for u in units} == {"hello", "cleanup"} and not refused


@pytest.mark.parametrize("text, seconds", [
    ("90", 90), ("2min", 120), ("2m", 120), ("1h30min", 5400), ("1.5h", 5400),
    ("1d", 86400), ("infinity", None),
])
def test_time_spans(text, seconds):
    assert parse_span(text) == seconds
