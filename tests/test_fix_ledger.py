"""Tests for fix-ledger. Every ledger is a temp file, and every notification goes to a temp file."""
import json, os, subprocess, sys, time

import pytest

TOOL = os.path.join(os.path.dirname(__file__), "..", "fix_ledger.py")
SCRATCH = "/tmp/claude-1000/s/123456789/scratchpad/x.json"


@pytest.fixture
def led(tmp_path):
    return str(tmp_path / "ledger.jsonl")


def run(args, home, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith("FIX_LEDGER") and k != "XDG_STATE_HOME"}
    e.update(HOME=str(home), **env)
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, env=e, timeout=60)


def fl(led, *args, **env):
    return run(["--ledger", led, *args], os.path.dirname(led), **env)


def rows(led):
    with open(led) as f:
        return [json.loads(line) for line in f]


def write(led, rs):
    with open(led, "w") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rs))


def read(path):
    with open(path) as f:
        return f.read()


def add(led, id, guard, *extra):
    return fl(led, "add", "--id", id, "--what", "defect " + id, "--guard", guard, *extra)


def ago(s):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - s))


@pytest.fixture
def flag(tmp_path):
    p = tmp_path / "flag"
    p.touch()
    return p


@pytest.fixture
def notify(tmp_path):
    """A notify command that records each call, and a reader that returns [(title, body)] in order."""
    box = tmp_path / "box"
    box.mkdir()
    cmd = f'f=$(mktemp {box}/n.XXXXXX); printf "%s\\n" "$FIX_LEDGER_TITLE" > "$f"; cat >> "$f"'

    def got():
        files = sorted(box.iterdir(), key=lambda p: p.stat().st_mtime_ns)
        return [tuple(p.read_text().split("\n", 1)) for p in files]
    return cmd, got


# --- the ledger ---

def test_add_and_duplicate(led):
    assert add(led, "a", "true").returncode == 0
    assert rows(led)[0]["status"] == "resolved"
    r = add(led, "a", "true")
    assert r.returncode != 0 and "already exists" in r.stderr


def test_add_refuses_failing_guard(led):
    r = add(led, "a", "false")
    assert r.returncode != 0 and not os.path.exists(led)
    assert add(led, "a", "false", "--allow-failing").returncode == 0
    assert rows(led)[0]["status"] == "reopened"


def test_atomic_write_valid_file(led):
    for i in range(5):
        add(led, f"r{i}", "true")
    assert [r["id"] for r in rows(led)] == [f"r{i}" for i in range(5)]
    assert not [f for f in os.listdir(os.path.dirname(led)) if f.startswith(".fix-ledger.")]
    assert "r0" in fl(led, "list").stdout


def test_default_path_follows_xdg_state_home(tmp_path):
    args = ["add", "--id", "a", "--what", "x", "--guard", "true"]
    assert run(args, tmp_path).returncode == 0
    assert (tmp_path / ".local/state/fix-ledger/ledger.jsonl").exists()
    assert run(args, tmp_path, XDG_STATE_HOME=str(tmp_path / "xdg")).returncode == 0
    assert (tmp_path / "xdg/fix-ledger/ledger.jsonl").exists()
    assert run(args, tmp_path, FIX_LEDGER=str(tmp_path / "own.jsonl")).returncode == 0
    assert (tmp_path / "own.jsonl").exists()


def test_compare_and_set(led):
    add(led, "a", "true")
    r = fl(led, "resolve", "--id", "a", "--expect", "reopened")
    assert r.returncode != 0 and "expected reopened" in r.stderr
    assert fl(led, "dismiss", "--id", "a", "--expect", "reopened").returncode != 0
    assert rows(led)[0]["status"] == "resolved"


def test_resolve_after_reopen_keeps_history(led):
    add(led, "a", "false", "--allow-failing")
    assert fl(led, "resolve", "--id", "a", "--expect", "reopened").returncode == 0
    row = rows(led)[0]
    assert row["status"] == "resolved" and len(row["history"]) == 3


# --- check ---

def test_check_holds(led):
    add(led, "a", "true")
    r = fl(led, "check")
    assert r.returncode == 0 and r.stdout.strip() == "FIX a HOLDS"


def test_check_reopens_on_failure(led, flag):
    add(led, "a", f"test -e {flag}")
    flag.unlink()  # break the fix
    r = fl(led, "check")
    assert r.returncode != 0 and r.stdout.strip() == "FIX a REOPENED"
    row = rows(led)[0]
    assert row["status"] == "reopened"
    assert row["history"][-1]["rc"] == 1 and row["history"][-1]["ts"]


def test_reopened_row_is_rerun_and_recovers(led, flag):
    add(led, "a", f"test -e {flag}")
    flag.unlink()
    assert fl(led, "check").stdout.strip() == "FIX a REOPENED"
    flag.touch()  # the cause went away
    r = fl(led, "check")
    assert r.returncode == 0 and r.stdout.strip() == "FIX a HOLDS"
    row = rows(led)[0]
    assert row["status"] == "resolved" and row["history"][-1]["from"] == "reopened"


def test_timeout(led, tmp_path):
    slow = tmp_path / "slow"
    add(led, "a", f"test -e {slow} && sleep 5 || true", "--timeout", "1")
    slow.touch()
    r = fl(led, "check")
    assert r.returncode != 0 and r.stdout.strip() == "FIX a TIMEOUT"
    assert rows(led)[0]["status"] == "reopened"


def test_rc2_is_blind_and_blind_is_rerun(led, tmp_path):
    blind = tmp_path / "blind"
    add(led, "a", f"if test -e {blind}; then echo BLIND; exit 2; fi")
    blind.touch()
    r = fl(led, "check")
    assert r.returncode != 0 and r.stdout.strip() == "FIX a BLIND"
    assert rows(led)[0]["status"] == "blind"
    blind.unlink()  # sight restored
    r = fl(led, "check")
    assert r.returncode == 0 and r.stdout.strip() == "FIX a HOLDS"
    assert rows(led)[0]["status"] == "resolved"


def test_missing_cwd_is_blind_and_other_rows_still_run(led, tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    add(led, "a", "true", "--cwd", str(d))
    add(led, "b", "true")
    d.rmdir()
    r = fl(led, "check")
    assert r.returncode == 1 and r.stdout.splitlines() == ["FIX a BLIND", "FIX b HOLDS"], r.stderr


def test_guard_output_that_is_not_utf8(led, flag):
    add(led, "a", f"test -e {flag} || {{ printf '\\377'; false; }}")
    flag.unlink()
    r = fl(led, "check")
    assert r.returncode == 1 and r.stdout.strip() == "FIX a REOPENED", r.stderr


def test_dismissed_never_reopens(led):
    add(led, "a", "true")
    assert fl(led, "dismiss", "--id", "a", "--expect", "resolved").returncode == 0
    write(led, [dict(rows(led)[0], guard="false")])
    r = fl(led, "check")
    assert r.returncode == 0 and r.stdout.strip() == "FIX a DISMISSED-SKIP"
    assert rows(led)[0]["status"] == "dismissed"


def test_dry_run_writes_nothing(led, flag):
    add(led, "a", f"test -e {flag}")
    flag.unlink()
    before = read(led)
    r = fl(led, "check", "--dry-run")
    assert r.returncode != 0 and "REOPENED" in r.stdout
    assert read(led) == before


def test_dry_run_reruns_reopened_without_writing(led):
    add(led, "a", "true")
    write(led, [dict(rows(led)[0], status="reopened")])
    before = read(led)
    r = fl(led, "check", "--dry-run")
    assert r.returncode == 0 and r.stdout.strip() == "FIX a HOLDS"
    assert read(led) == before


# --- notifications ---

def test_blind_pushes_once_then_daily(led, notify):
    cmd, got = notify
    add(led, "a", "exit 2", "--allow-failing")
    assert rows(led)[0]["status"] == "blind"
    fl(led, "check", "--notify", cmd)
    assert got() == [("fix-ledger blind", "a: defect a")]
    fl(led, "check", "--notify", cmd)  # same day, still blind: no second one
    assert len(got()) == 1
    write(led, [dict(rows(led)[0], last_push=ago(21 * 3600))])  # the next daily run
    fl(led, "check", FIX_LEDGER_NOTIFY=cmd)
    assert len(got()) == 2


def test_reopened_pushes_again_on_changed_output(led, notify, tmp_path):
    cmd, got = notify
    msg = tmp_path / "msg"
    msg.write_text("first\n")
    add(led, "a", f"cat {msg}; false", "--allow-failing")
    fl(led, "check", "--notify", cmd)
    n = len(got())
    fl(led, "check", "--notify", cmd)  # same output: no repeat
    assert len(got()) == n
    msg.write_text("second\n")
    fl(led, "check", "--notify", cmd)
    assert len(got()) == n + 1 and got()[-1][0] == "fix-ledger reopened"


def reopened_row(since_s, out="boom"):
    t = ago(since_s)
    return {"id": "a", "what": "defect a", "guard": f"echo {out}; false", "status": "reopened", "added": t,
            "history": [{"ts": t, "from": None, "to": "resolved"}, {"ts": t, "from": "resolved", "to": "reopened", "output": out}],
            "last_output": out, "last_push": t}


def test_row_reopened_past_a_day_gets_a_daily_digest(led, notify):
    cmd, got = notify
    write(led, [reopened_row(30 * 3600)])
    fl(led, "check", "--notify", cmd)
    assert [t for t, _ in got()] == ["fix-ledger digest: 1 still reopened"] and "defect a" in got()[0][1]
    fl(led, "check", "--notify", cmd)
    assert len(got()) == 1  # one digest a day
    write(led, [dict(rows(led)[0], last_digest=ago(21 * 3600))])
    fl(led, "check", "--notify", cmd)
    assert len(got()) == 2


def test_fresh_reopen_is_not_in_the_digest(led, notify):
    cmd, got = notify
    write(led, [reopened_row(2 * 3600)])
    fl(led, "check", "--notify", cmd)
    assert got() == []


def test_no_notify_command_says_so(led):
    add(led, "a", "exit 2", "--allow-failing")
    assert "FIX PUSH-SKIPPED no notify command set" in fl(led, "check").stderr


def test_failed_notify_command_says_so(led):
    add(led, "a", "exit 2", "--allow-failing")
    r = fl(led, "check", "--notify", "echo no route >&2; exit 7")
    assert r.returncode == 1 and "FIX PUSH-FAILED rc=7 no route" in r.stderr


# --- set-guard and lint. Every live command below sits behind `echo`, so a broken refusal still runs nothing. ---

def test_add_refuses_session_scratchpad_path(led):
    r = add(led, "a", f"echo {SCRATCH}")
    assert r.returncode != 0 and "scratchpad" in r.stderr and not os.path.exists(led)
    assert add(led, "a", f"echo {SCRATCH}", "--allow-session-path").returncode == 0


def test_set_guard_replaces_guard_with_cas_and_history(led):
    add(led, "a", "false", "--allow-failing")
    r = fl(led, "set-guard", "--id", "a", "--expect", "resolved", "--guard", "true")
    assert r.returncode != 0 and "expected resolved" in r.stderr
    r = fl(led, "set-guard", "--id", "a", "--expect", "reopened", "--guard", f"echo {SCRATCH}")
    assert r.returncode != 0 and "scratchpad" in r.stderr and rows(led)[0]["guard"] == "false"
    r = fl(led, "set-guard", "--id", "a", "--expect", "reopened", "--guard", "true")
    assert r.returncode == 0, r.stderr
    row = rows(led)[0]
    assert row["guard"] == "true" and row["status"] == "resolved"
    assert row["history"][-1]["old_guard"] == "false" and row["history"][-1]["by"] == "set-guard"


def test_set_guard_refuses_failing_guard(led):
    add(led, "a", "true")
    r = fl(led, "set-guard", "--id", "a", "--expect", "resolved", "--guard", "false")
    assert r.returncode != 0 and rows(led)[0]["guard"] == "true"


def test_set_guard_allow_failing_keeps_the_row_open(led):
    add(led, "a", "false", "--allow-failing")
    r = fl(led, "set-guard", "--id", "a", "--expect", "reopened", "--guard", "exit 3", "--allow-failing")
    assert r.returncode == 0 and "stays reopened" in r.stdout
    assert rows(led)[0]["guard"] == "exit 3" and rows(led)[0]["status"] == "reopened"


@pytest.mark.parametrize("guard", ["echo tmux send-keys", "echo tmux send -t x y", "echo schtasks.exe /Query",
                                   "echo powershell.exe -c 1", "echo wsl.exe --status", "echo systemctl --user restart x"])
def test_add_refuses_a_live_guard(led, guard):
    r = add(led, "a", guard)
    assert r.returncode != 0 and "refused" in r.stderr and "--live-ok" in r.stderr and not os.path.exists(led)


def test_lint_flags_live_rows(led):
    base = {"what": "x", "status": "resolved", "added": ago(0), "history": []}
    write(led, [dict(base, id="task", guard="echo schtasks.exe"), dict(base, id="unit", guard="echo systemctl"),
                dict(base, id="plain", guard="test -e /etc/hostname"),
                dict(base, id="off", guard="echo systemctl", status="dismissed")])
    r = fl(led, "lint")
    assert r.returncode == 1, r.stdout + r.stderr
    assert [line.split(":")[0] for line in r.stdout.splitlines() if line.startswith("LINT ")] == ["LINT task", "LINT unit"]
    assert "fix-ledger lint: 2 row(s) flagged" in r.stdout


def test_live_ok_admits_and_lint_passes_it(led):
    assert add(led, "a", "echo systemctl", "--live-ok").returncode == 0
    assert rows(led)[0]["live_ok"] is True and fl(led, "lint").returncode == 0


def test_set_guard_refuses_a_live_guard_and_lint_guard_mode(led):
    add(led, "a", "true")
    r = fl(led, "set-guard", "--id", "a", "--expect", "resolved", "--guard", "echo systemctl")
    assert r.returncode != 0 and "--live-ok" in r.stderr and rows(led)[0]["guard"] == "true"
    assert fl(led, "lint", "--guard", "echo systemctl").returncode == 1
    assert fl(led, "lint", "--guard", "test -e /etc/hostname").returncode == 0
