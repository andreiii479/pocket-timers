import threading
import time

from helpers import make_unit, shell

from pocket_timers.runner import TIMED_OUT, Runner
from pocket_timers.telegram import TOKEN_VARIABLE


def test_steps_run_in_order_with_the_units_settings(tmp_path):
    unit = make_unit(shell("echo one $WHO >> out"), shell("echo two >> out"),
                     workdir=tmp_path, env={"WHO": "me"})
    report = Runner().run(unit)
    assert (tmp_path / "out").read_text() == "one me\ntwo\n"
    assert report.complete and str(report) == "ok"


def test_a_failure_abandons_the_steps_after_it(tmp_path):
    unit = make_unit(shell("exit 3"), shell("touch out"), workdir=tmp_path)
    report = Runner().run(unit)
    assert report.steps == {0: "exited with code 3"}
    assert not report.complete and not (tmp_path / "out").exists()


def test_a_step_that_may_fail_does_not(tmp_path):
    unit = make_unit(shell("exit 3", may_fail=True), shell("touch out"),
                     workdir=tmp_path)
    report = Runner().run(unit)
    assert report.complete and (tmp_path / "out").exists()
    assert str(report) == "done, 1 step(s) failed"


def test_a_missing_program_is_a_failure_not_a_crash():
    report = Runner().run(make_unit(shell("true"), workdir="/no/such/folder"))
    assert "could not start" in report.steps[0]


def test_the_time_limit_covers_all_steps_together(tmp_path):
    unit = make_unit(shell("sleep 0.3"), shell("sleep 30", may_fail=True),
                     shell("touch out"), workdir=tmp_path, timeout=0.6)
    began = time.monotonic()
    report = Runner().run(unit)
    assert time.monotonic() - began < 5
    assert report.steps == {0: None, 1: TIMED_OUT}
    assert not report.complete and not (tmp_path / "out").exists()


def test_a_timeout_also_ends_what_the_step_started(tmp_path):
    """Killing only the shell would leave its background job running."""
    unit = make_unit(shell("(sleep 1; touch out) & wait"), workdir=tmp_path,
                     timeout=0.3)
    Runner().run(unit)
    time.sleep(1.2)
    assert not (tmp_path / "out").exists()


def test_a_step_that_ignores_sigterm_is_killed():
    unit = make_unit(shell("trap '' TERM; while :; do sleep 0.1; done"),
                     timeout=0.3)
    began = time.monotonic()
    assert Runner(kill_after=0.5).run(unit).steps == {0: TIMED_OUT}
    assert time.monotonic() - began < 5


def test_stop_ends_the_running_step_and_starts_no_other(tmp_path):
    runner = Runner()
    unit = make_unit(shell("touch started; sleep 30", may_fail=True),
                     shell("touch out"), workdir=tmp_path)
    thread = threading.Thread(target=runner.run, args=(unit,))
    thread.start()
    while not (tmp_path / "started").exists():
        time.sleep(0.01)
    runner.stop()
    thread.join(5)
    assert not thread.is_alive() and not (tmp_path / "out").exists()
    assert "not started" in runner.run(unit).steps[0]


def test_jobs_do_not_get_the_telegram_token(tmp_path, monkeypatch):
    monkeypatch.setenv(TOKEN_VARIABLE, "secret")
    Runner().run(make_unit(shell("env > out"), workdir=tmp_path))
    assert "secret" not in (tmp_path / "out").read_text()
