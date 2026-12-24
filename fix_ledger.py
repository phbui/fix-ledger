#!/usr/bin/env python3
"""fix-ledger: a flat ledger of fixes and the guards that catch their recurrence.

Each row is a defect, a guard (a shell command that exits 0 while the fix holds) and a status: resolved,
reopened, blind or dismissed. `check` re-runs every guard that is not dismissed, reopened and blind rows
included. A failing or timed-out guard reopens its row. A guard that exits 2 cannot see what it guards, so its
row turns blind instead. A passing guard returns any row to resolved. A dismissed row is never run. Manual
status changes use compare-and-set (--expect).

Storage: JSON Lines at $XDG_STATE_HOME/fix-ledger/ledger.jsonl, by default under ~/.local/state. FIX_LEDGER or
--ledger overrides it. Writes take an fcntl lock and replace the file atomically.

TRUST BOUNDARY: guards and the notify command run with shell=True. The ledger is the owner's own file, so its
commands are as trusted as the owner's crontab. Never point --ledger at a file another user can write.

Notifications: a real `check` notifies when a row turns reopened or blind, when a reopened row's output changes,
and once a day while a row stays blind. While any row stays reopened past 24 h, one digest a day lists them.
The notify command (--notify or FIX_LEDGER_NOTIFY) gets the title in $FIX_LEDGER_TITLE and the body on stdin.

Live guards: guards run at every check, so one that types into a terminal or drives Windows or systemd can do
harm. `add` and `set-guard` refuse such a guard unless --live-ok, and `lint` lists every row that holds one.
"""
import argparse, calendar, contextlib, fcntl, json, os, re, subprocess, sys, tempfile, time

STATUSES = ("resolved", "reopened", "blind", "dismissed")
BLIND_RC = 2
BLIND_REPEAT_S = 20 * 3600  # check is meant to run daily; 20 h keeps one notification per run while blind
DIGEST_AFTER_S = 24 * 3600   # a row reopened this long gets into the daily digest
DIGEST_REPEAT_S = 20 * 3600  # one digest per daily run
NOTIFY_TIMEOUT_S = 30

# A Claude Code session's scratchpad (/tmp/claude-<uid>/s/<session>/scratchpad) vanishes when that session ends. A
# guard that needs it fails later, a guard defect that reads as a reopened fix.
SESSION_PATH = re.compile(r"/claude-\d+/s/\d+/scratchpad")

# A guard that could act on a live terminal, Windows or systemd. tmux `send` is send-keys' short alias.
LIVE_GUARD = re.compile(r"send-keys|\btmux\b[^|;&]*\bsend\b|schtasks|powershell|wsl\.exe|systemctl", re.I)


def lint_guard(guard, live_ok=False, allow_session_path=False):
    """The reasons a guard may not enter the ledger, [] when it may."""
    why = []
    m = LIVE_GUARD.search(guard)
    if m and not live_ok:
        why.append(f"the guard runs '{m.group(0)}', which can act on a live terminal, Windows or systemd at every check. "
                   "Pass --live-ok after checking it is harmless")
    if not allow_session_path and SESSION_PATH.search(guard):
        why.append("the guard names a Claude Code session scratchpad, which is deleted when that session ends. "
                   "Use mktemp (d=$(mktemp -d) && ... ; rm -rf \"$d\") or a durable path. --allow-session-path overrides")
    return why


def refuse_lint(guard, live_ok, allow_session_path):
    why = lint_guard(guard, live_ok, allow_session_path)
    if why:
        sys.exit("refused: " + "; ".join(why) + ".")


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def age_s(ts):
    if not ts:
        return float("inf")
    return time.time() - calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))


def ledger_path(a):
    state = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return os.path.expanduser(a.ledger or os.environ.get("FIX_LEDGER") or os.path.join(state, "fix-ledger", "ledger.jsonl"))


@contextlib.contextmanager
def locked(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        yield


def load(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(l) for l in f if l.strip()]


def save(path, rows):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".fix-ledger.")
    with os.fdopen(fd, "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def run_guard(row):
    """Return (rc, tail, timed_out). rc is None on timeout."""
    cwd = row.get("cwd") or None
    if cwd and not os.path.isdir(cwd):  # one deleted folder must not stop the check of every other row
        return BLIND_RC, f"cwd is not a directory: {cwd}", False
    try:
        p = subprocess.run(row["guard"], shell=True, cwd=cwd, capture_output=True,
                           text=True, errors="replace", timeout=row.get("timeout", 120))
        out = (p.stdout or "") + (p.stderr or "")
        return p.returncode, "\n".join(out.splitlines()[-20:]), False
    except subprocess.TimeoutExpired as e:
        out = e.stdout or b""
        out = out.decode(errors="replace") if isinstance(out, bytes) else out
        return None, "\n".join(out.splitlines()[-20:]), True


def set_status(row, status, **info):
    row["history"].append({"ts": now(), "from": row["status"], "to": status, **info})
    row["status"] = status


def push(cmd, title, body):
    if not cmd:
        print("FIX PUSH-SKIPPED no notify command set (--notify or FIX_LEDGER_NOTIFY)", file=sys.stderr)
        return
    try:
        p = subprocess.run(cmd, shell=True, input=body, capture_output=True, text=True, errors="replace",
                           timeout=NOTIFY_TIMEOUT_S, env=dict(os.environ, FIX_LEDGER_TITLE=title))
    except subprocess.TimeoutExpired:
        print(f"FIX PUSH-FAILED timeout after {NOTIFY_TIMEOUT_S} s", file=sys.stderr)
        return
    if p.returncode != 0:
        print(f"FIX PUSH-FAILED rc={p.returncode} {(p.stderr or p.stdout).strip()[-300:]}", file=sys.stderr)


def reopened_since(row):
    for h in reversed(row.get("history") or []):
        if h.get("to") == "reopened":
            return h.get("ts")
    return None


def cmd_add(a, path):
    refuse_lint(a.guard, a.live_ok, a.allow_session_path)
    with locked(path):
        rows = load(path)
        if any(r["id"] == a.id for r in rows):
            sys.exit(f"refused: id {a.id} already exists")
        row = {"id": a.id, "what": a.what, "guard": a.guard, "commit": a.commit, "cwd": a.cwd,
               "timeout": a.timeout, "status": "resolved", "added": now(),
               "history": []}
        if a.live_ok:
            row["live_ok"] = True
        row["history"].append({"ts": now(), "from": None, "to": "resolved"})
        rc, tail, to = run_guard(row)
        if rc != 0 and not a.allow_failing:
            sys.exit(f"refused: guard fails right now ({'timeout' if to else 'rc=' + str(rc)}), "
                     f"so it is not a fix. Use --allow-failing to record it anyway.\n{tail}")
        if rc != 0:
            row["status"] = "blind" if rc == BLIND_RC else "reopened"
            row["history"].append({"ts": now(), "from": "resolved", "to": row["status"], "note": "added failing"})
        rows.append(row)
        save(path, rows)
    print(f"FIX {a.id} ADDED {row['status']}")


def cmd_check(a, path):
    notify = a.notify or os.environ.get("FIX_LEDGER_NOTIFY")
    bad = 0
    pushes = {"reopened": [], "blind": []}
    with locked(path):
        rows = load(path)
        for r in rows:
            if a.id and r["id"] != a.id:
                continue
            if r["status"] == "dismissed":
                print(f"FIX {r['id']} DISMISSED-SKIP")
                continue
            prev = r["status"]
            rc, tail, to = run_guard(r)
            if not a.dry_run:
                r["last_check"] = now()
            if rc == 0:
                print(f"FIX {r['id']} HOLDS")
                if prev != "resolved" and not a.dry_run:
                    set_status(r, "resolved", by="check")
                    r.pop("last_push", None); r.pop("last_output", None)
                continue
            bad += 1
            new = "blind" if rc == BLIND_RC else "reopened"
            print(f"FIX {r['id']} {'TIMEOUT' if to else new.upper()}")
            if a.dry_run:
                continue
            last_out = r.get("last_output", r["history"][-1].get("output") if r["history"] else None)
            if new != prev:
                set_status(r, new, rc=rc, timeout=to, output=tail)
                due = True
            elif new == "blind":
                due = age_s(r.get("last_push")) >= BLIND_REPEAT_S
            else:
                due = tail != last_out
            r["last_output"] = tail
            if due:
                r["last_push"] = now()
                pushes[new].append(r)
        if a.id and not any(r["id"] == a.id for r in rows):
            sys.exit(f"no such id {a.id}")
        # A row that stays reopened is pushed once and then only on changed output. Once a day, list every row
        # reopened for over 24 h, so a fix that stays broken is never silent.
        digest = []
        if not a.dry_run:
            for r in rows:
                if (r["status"] == "reopened" and age_s(reopened_since(r)) >= DIGEST_AFTER_S
                        and age_s(r.get("last_digest")) >= DIGEST_REPEAT_S):
                    r["last_digest"] = now()
                    digest.append(r)
            save(path, rows)
    for kind, rs in pushes.items():
        if rs:
            push(notify, f"fix-ledger {kind}", "\n".join(f"{r['id']}: {r['what']}" for r in rs))
    if digest:
        push(notify, f"fix-ledger digest: {len(digest)} still reopened",
             "\n".join(f"{r['id']}: reopened since {reopened_since(r)}: {r['what']}" for r in digest))
    sys.exit(1 if bad else 0)


def cas(a, path, new):
    with locked(path):
        rows = load(path)
        for r in rows:
            if r["id"] == a.id:
                if r["status"] != a.expect:
                    sys.exit(f"refused: {a.id} is {r['status']}, expected {a.expect}")
                set_status(r, new, by="cli")
                save(path, rows)
                print(f"FIX {a.id} {new.upper()}")
                return
    sys.exit(f"no such id {a.id}")


def cmd_set_guard(a, path):
    """Replace a row's guard under compare-and-set. The new guard must pass now, like `add`. The old guard stays in history."""
    refuse_lint(a.guard, a.live_ok, a.allow_session_path)
    with locked(path):
        rows = load(path)
        for r in rows:
            if r["id"] != a.id:
                continue
            if r["status"] != a.expect:
                sys.exit(f"refused: {a.id} is {r['status']}, expected {a.expect}")
            trial = dict(r, guard=a.guard, timeout=a.timeout or r.get("timeout", 120))
            rc, tail, to = run_guard(trial)
            if rc != 0 and not a.allow_failing:
                sys.exit(f"refused: the new guard fails right now ({'timeout' if to else 'rc=' + str(rc)}).\n{tail}")
            old = r["guard"]
            r["guard"], r["timeout"] = trial["guard"], trial["timeout"]
            if a.live_ok:
                r["live_ok"] = True
            else:
                r.pop("live_ok", None)
            r["last_check"] = now()
            r.pop("last_push", None); r.pop("last_output", None)
            if rc != 0:  # --allow-failing swaps the guard of a row whose defect is live now; it stays open
                r["history"].append({"ts": now(), "from": r["status"], "to": r["status"], "by": "set-guard", "old_guard": old})
                save(path, rows)
                print(f"FIX {a.id} GUARD-SET, still failing ({'timeout' if to else 'rc=' + str(rc)}), so it stays {r['status']}")
                return
            set_status(r, "resolved", by="set-guard", old_guard=old)
            save(path, rows)
            print(f"FIX {a.id} GUARD-SET resolved")
            return
    sys.exit(f"no such id {a.id}")


def cmd_lint(a, path):
    """Every row whose guard may not be in the ledger. Exit 1 when any; --guard lints one command."""
    if a.guard is not None:
        why = lint_guard(a.guard)
        for w in why:
            print(f"LINT guard: {w}")
        sys.exit(1 if why else 0)
    bad = 0
    for r in load(path):
        if r["status"] == "dismissed":
            continue
        why = lint_guard(r["guard"], r.get("live_ok", False), True)
        for w in why:
            bad += 1
            print(f"LINT {r['id']}: {w}")
    print(f"fix-ledger lint: {bad} row(s) flagged")
    sys.exit(1 if bad else 0)


def cmd_list(a, path):
    for r in load(path):
        if a.status and r["status"] != a.status:
            continue
        print(f"{r['id']:<28} {r['status']:<10} {r.get('last_check') or r['added']:<21} {r['what']}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="fix-ledger", description="Record fixes with guard commands, and re-run the guards.")
    p.add_argument("--ledger", help="ledger file (default: $FIX_LEDGER, else the XDG state directory)")
    s = p.add_subparsers(dest="cmd", required=True)
    live_help = "allow a guard that names a live terminal, Windows or systemd command"
    x = s.add_parser("add", help="record a fix; its guard must pass now")
    x.add_argument("--id", required=True); x.add_argument("--what", required=True)
    x.add_argument("--guard", required=True); x.add_argument("--commit"); x.add_argument("--cwd")
    x.add_argument("--timeout", type=int, default=120); x.add_argument("--allow-failing", action="store_true")
    x.add_argument("--allow-session-path", action="store_true")
    x.add_argument("--live-ok", action="store_true", help=live_help)
    x = s.add_parser("set-guard", help="replace a row's guard")
    x.add_argument("--id", required=True); x.add_argument("--expect", required=True, choices=STATUSES)
    x.add_argument("--guard", required=True); x.add_argument("--timeout", type=int)
    x.add_argument("--allow-session-path", action="store_true")
    x.add_argument("--live-ok", action="store_true", help=live_help)
    x.add_argument("--allow-failing", action="store_true", help="set a guard that fails now; the row keeps its open status")
    x = s.add_parser("lint", help="list guards that should not run unattended")
    x.add_argument("--guard", help="lint this one command instead of the ledger")
    x = s.add_parser("check", help="re-run the guards; exit 1 when any fails")
    x.add_argument("--id"); x.add_argument("--dry-run", action="store_true", help="run the guards, but write and send nothing")
    x.add_argument("--notify", help="shell command run on a change: title in $FIX_LEDGER_TITLE, body on stdin "
                                    "(default: $FIX_LEDGER_NOTIFY)")
    x = s.add_parser("resolve", help="mark a row resolved by hand")
    x.add_argument("--id", required=True); x.add_argument("--expect", required=True, choices=STATUSES)
    x = s.add_parser("dismiss", help="stop running a row's guard")
    x.add_argument("--id", required=True); x.add_argument("--expect", required=True, choices=STATUSES)
    x = s.add_parser("list", help="print the ledger")
    x.add_argument("--status", choices=STATUSES)
    a = p.parse_args(argv)
    path = ledger_path(a)
    {"add": cmd_add, "check": cmd_check, "lint": cmd_lint, "set-guard": cmd_set_guard, "list": cmd_list,
     "resolve": lambda a, p_: cas(a, p_, "resolved"),
     "dismiss": lambda a, p_: cas(a, p_, "dismissed")}[a.cmd](a, path)


if __name__ == "__main__":
    main()
