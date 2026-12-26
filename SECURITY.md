# Security policy

## Reporting a vulnerability

Report privately through GitHub's private vulnerability reporting, which is enabled for this repository: open https://github.com/phbui/fix-ledger/security/advisories/new and describe what you found. Do not open a public issue for a vulnerability. You will get a first reply within 14 days. A fix or a documented workaround follows in the next release, and the advisory is published when the fix lands.

## Supported versions

The `main` branch and the most recent tagged release receive fixes. Older tags do not.

## What this software does on your machine

1. **The ledger is a list of commands that run.** `check` runs every guard in a shell with your permissions. Anyone who can write to the ledger can run commands as you. Keep it writable by you alone, and never point `--ledger` at a file from someone else.
2. **The refusal of live guards is not a sandbox.** `add` and `set-guard` refuse guards that name `systemctl`, `powershell`, `schtasks`, `wsl.exe` or tmux key sending. The match is on the text alone, so another harmful command passes.
3. **The ledger stores output.** It keeps the last lines that a guard printed, and a notification can carry the description of a row. Keep secrets out of guards, descriptions and guard output.
4. **It opens no network connection.** A guard or a notify command that you write may do so. The `ntfy.sh` example in the README sends the title and the details to that service, where anyone who knows the topic can read them.

## Scope

In scope: `fix_ledger.py` and the package on PyPI. Out of scope: the commands that you give it, bash, Python and the operating system.
