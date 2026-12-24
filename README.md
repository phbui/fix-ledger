# fix-ledger

fix-ledger records a shell command with each bug you fix, and reruns those commands later to tell you when a bug has come back.

```console
$ echo "max_connections = 200" > db.conf
$ fix-ledger add --id db-conns --what "db ran out of connections" \
    --cwd "$PWD" --guard "grep 'max_connections = 200' db.conf"
FIX db-conns ADDED resolved
$ fix-ledger check
FIX db-conns HOLDS
$ echo "max_connections = 100" > db.conf   # someone puts the old value back
$ fix-ledger check
FIX db-conns REOPENED
FIX PUSH-SKIPPED no notify command set (--notify or FIX_LEDGER_NOTIFY)
```

## Install

```sh
uv tool install git+https://github.com/phbui/fix-ledger
```

It is one Python file with no dependencies. It needs Python 3.10 or later and has been tested on Linux only. It does not run on Windows, because it uses `fcntl`.

## How it works

Each row in the ledger holds a defect, a guard and a status. The guard is a shell command that exits 0 while the fix holds. `add` runs the guard and refuses it if it fails. `check` runs every guard again, updates each status and exits 1 if any guard failed. Exit code 2 means the guard could not look, for example because `grep` found no file, so the row turns `blind` and not `reopened`. A row returns to `resolved` when its guard passes again. The ledger is a JSON Lines file at `~/.local/state/fix-ledger/ledger.jsonl`. Set `XDG_STATE_HOME`, `FIX_LEDGER` or `--ledger` to move it.

Other commands are `list`, `set-guard`, `resolve`, `dismiss` and `lint`. Run `fix-ledger <command> --help` for the options.

## Run it every day

Add a line to your crontab. The notify command is optional. It gets the title in `$FIX_LEDGER_TITLE` and the details on standard input.

```
30 6 * * * FIX_LEDGER_NOTIFY='curl -sf -H "Title: $FIX_LEDGER_TITLE" --data-binary @- https://ntfy.sh/YOUR-TOPIC' ~/.local/bin/fix-ledger check
```

It notifies when a row changes to `reopened` or `blind`, and when a reopened row prints something new. A row that stays broken is repeated about once a day.

## What it does not do

- It has no scheduler. Use cron or a systemd timer.
- It does not check that a guard would have caught the bug. `true` is accepted. Run your guard on the broken state first.
- It does not sandbox guards. They run in `/bin/sh` with your permissions, so bash-only syntax such as `[[ ]]` can fail, so keep the ledger writable by you alone.
- It does not kill the child processes of a guard that times out, only the shell that started them.
- It does not retry a notification that failed. It prints `PUSH-FAILED`.
- It refuses guards that name `systemctl`, `powershell`, `schtasks`, `wsl.exe` or tmux key sending, because a daily check should not change a machine. The match is on the text alone, so a harmless `systemctl is-active` needs `--live-ok`.

If the bug is in a code repository, a regression test in CI is the better tool. This one is for machines, services and configuration that have no test suite.

## Related

- [goss](https://github.com/goss-org/goss) checks a server against a declared state.
- [Sentry](https://docs.sentry.io/product/issues/states-triage/) marks a resolved issue as regressed when the error happens again.
- [ClusterFuzz](https://google.github.io/clusterfuzz/using-clusterfuzz/workflows/fixing-a-bug/) keeps a test case for each fuzzing bug and reruns it until the bug is fixed.

## Tests

```sh
uvx pytest
```

Written with Claude Code under my direction; I read and tested it.

Licence: Apache-2.0.
