# pocket-timers

Runs systemd `.timer` and `.service` files on machines that have no systemd,
such as an Android phone (Termux with proot) or most Docker containers.

If a job already runs from a systemd timer on your laptop or server, you can
point pocket-timers at the same files on the other machine. There is no second
copy of the schedule to keep in sync. It needs Python 3.10 or newer on Linux
and nothing else.

## Try it

```console
$ pip install .
$ pocket-timers list examples --timezone Europe/Bucharest
2026-12-27 16:11:00  hello
    /bin/sh -c 'echo "hello $WHO"'
2026-12-28 03:30:00  cleanup
    (may fail) /bin/rm pocket-timers-example.txt
    /bin/echo 'cleaned up'
$ pocket-timers run examples
```

| Command | What it does |
|---|---|
| `pocket-timers list FOLDER` | Shows what would run and when, and any file it refuses |
| `pocket-timers run FOLDER` | Runs the timers until you stop it |
| `pocket-timers start FOLDER NAME` | Runs one unit now |
| `pocket-timers test-alert` | Sends a test Telegram message |

## What it supports

| File | Settings |
|---|---|
| `.timer` | `OnCalendar` (daily schedules), `RandomizedDelaySec`, `Persistent`, `Unit` |
| `.service` | `Type` (`oneshot`, `simple`, `exec`), `ExecStart` with the `-` prefix, `WorkingDirectory`, `Environment`, `TimeoutStartSec` |

`OnCalendar` accepts times such as `03:30`, `*:00/15`, `10..18:00` and
`*-*-* *:20,50:00`. Weekdays, dates and shortcuts such as `daily` are not
supported yet.

**It refuses what it cannot run faithfully.** A setting that would change what
runs or when, such as `OnBootSec=`, `User=` or `EnvironmentFile=`, stops that
unit from loading, with the reason. Settings that only limit a job, such as
`Nice=`, are ignored, and `list` shows which.

It behaves like systemd in these ways:

- Units run side by side, but a unit never runs twice at once. A slot that
  passes while it is still running is skipped.
- A failed `ExecStart=` line stops the lines after it, unless it starts with `-`.
- When the clocks change, run times match what systemd itself works out.

And differs in these:

- A `Persistent=` unit that failed runs again when the scheduler restarts.
  systemd remembers only that it was started.
- A process that a finished job left in the background is not stopped.
- If pocket-timers itself is killed with `SIGKILL`, running jobs carry on.

## Small machines

Add `X-Alone=yes` to the `[Service]` section of heavy jobs. They then run one at
a time, and with `--min-free-mb 500` they also wait for 500 MB of free memory,
for up to three hours. systemd ignores settings that start with `X-`, so the
file still works there.

## Alerts

Without systemd there is no `systemctl --failed`, so pocket-timers can tell you
over Telegram when a job breaks:

- a daily job alerts on its first failure,
- a more frequent job alerts after three failures in a row over at least 15
  minutes, so a short network drop stays quiet,
- a job that has not finished for three slots alerts as well, because a job
  that hangs never reports a failure.

You get one message when it breaks and one when it works again. Messages that
cannot be sent wait, and go out together later.

To turn it on, create a bot with [@BotFather](https://t.me/BotFather), send it
any message, find your chat id at
`https://api.telegram.org/bot<token>/getUpdates`, and set:

```sh
export POCKET_TIMERS_TELEGRAM_TOKEN=...
export POCKET_TIMERS_TELEGRAM_CHAT_ID=...
pocket-timers test-alert
```

Without these variables, alerts only go to the log. The jobs themselves never
see the token.

## Tests

```console
$ pip install -e ".[test]"
$ pytest
```

Where `systemd-analyze` is installed, the schedule tests also compare every
answer with systemd's own, including around both clock changes.

## Background

This started inside a private data-collection project. An earlier version has
run its timers on an old Android phone since September 2026. I wrote it
together with Claude, Anthropic's AI model.

MIT licence.
