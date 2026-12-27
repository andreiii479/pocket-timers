"""The program as a user starts it."""
import os
import signal
import subprocess
import sys
import time

import pytest


@pytest.fixture
def folder(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    (units / "tick.timer").write_text("[Timer]\nOnCalendar=*:*:*\n")
    (units / "tick.service").write_text(
        f"[Service]\nType=oneshot\nWorkingDirectory={tmp_path}\n"
        f"ExecStart=/bin/sh -c 'echo x >> out'\n")
    return tmp_path


def command(folder, *args):
    return [sys.executable, "-m", "pocket_timers", *args]


def run_args(folder):
    return command(folder, "run", str(folder / "units"), "--timezone", "UTC",
                   "--state", str(folder / "state"))


def finish(args, **settings):
    return subprocess.run(args, capture_output=True, text=True, timeout=30,
                          **settings)


def test_run_then_sigterm(folder):
    process = subprocess.Popen(run_args(folder), stdout=subprocess.PIPE,
                               text=True)
    time.sleep(3.5)
    second = finish(run_args(folder))
    process.send_signal(signal.SIGTERM)
    out, _ = process.communicate(timeout=30)
    assert process.returncode == 0 and "stopped" in out
    assert (folder / "out").read_text().count("x") >= 2
    assert second.returncode == 1 and "already running" in second.stderr
    assert not list((folder / "state").glob("*.tmp"))


def test_list_shows_the_schedule_and_what_was_refused(folder):
    (folder / "units" / "bad.timer").write_text("[Timer]\nOnBootSec=1min\n")
    result = finish(command(folder, "list", str(folder / "units"),
                            "--timezone", "UTC"))
    assert "tick" in result.stdout and "echo x" in result.stdout
    assert "bad: not loaded" in result.stderr and result.returncode == 1


def test_start_runs_one_unit_now(folder):
    units = str(folder / "units")
    assert finish(command(folder, "start", units, "tick")).returncode == 0
    assert (folder / "out").read_text() == "x\n"
    assert finish(command(folder, "start", units, "nope")).returncode == 2


def test_the_time_zone_comes_from_tz_or_the_option(folder):
    args = command(folder, "list", str(folder / "units"))
    env = {**os.environ, "TZ": "Not/AZone"}
    assert "--timezone" in finish(args, env=env).stderr
    assert finish(args, env={**env, "TZ": "Asia/Tokyo"}).returncode == 0


def test_test_alert_needs_the_variables(folder):
    env = {k: v for k, v in os.environ.items() if "TELEGRAM" not in k}
    result = finish(command(folder, "test-alert"), env=env)
    assert result.returncode == 2 and "TELEGRAM_TOKEN" in result.stderr
