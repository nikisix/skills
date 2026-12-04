"""run.sh end to end with a fake `claude` (CLAUDE_BIN) so no model is called."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

SKILL = Path(__file__).parent.parent
FIX = Path(__file__).parent / "fixtures"
FAKE_CLAUDE = '''#!/usr/bin/env python3
import json, sys
prompt = sys.stdin.read()
d = json.load(open(%r))
d["title"] = "Second" if "SECOND" in prompt else d["title"]
d["attendees"] = ["Nick"]
print(json.dumps([{"type": "result", "result": json.dumps(d)}]))
'''


@pytest.fixture
def org(org_dir, tmp_path):
    shutil.copy(FIX / "worklog-sample.org", org_dir / "worklog.org")
    old = time.time() - 3600
    os.utime(org_dir / "worklog.org", (old, old))
    fake = tmp_path / "claude"
    fake.write_text(FAKE_CLAUDE % str(FIX / "digest-good.json"))
    fake.chmod(0o755)
    # run.sh fetches from Teams whenever an `m365` is on PATH; this one answers "[]" to everything so
    # no test reaches the real tenant (the chats route would otherwise pull live transcripts in here)
    shim = tmp_path / "bin" / "m365"
    shim.parent.mkdir()
    shim.write_text("#!/bin/bash\necho '[]'\n")
    shim.chmod(0o755)
    return org_dir, fake


def run(org_dir, fake, *args):
    env = {**os.environ, "MEETINGS_ORG_DIR": str(org_dir), "CLAUDE_BIN": str(fake),
           "PATH": f"{fake.parent / 'bin'}:{os.environ['PATH']}"}
    return subprocess.run(["bash", str(SKILL / "scripts" / "run.sh"), *args], env=env, capture_output=True, text=True)


def test_reused_filename_is_redigested(org):
    org_dir, fake = org
    inbox = org_dir / "meetings" / "inbox"
    shutil.copy(FIX / "2026-10-20-rob-1-1.txt", inbox / "2026-10-20-rob-1-1.txt")
    assert run(org_dir, fake, "daily").returncode == 0
    (inbox / "2026-10-20-rob-1-1.txt").write_text("title: Rob 1:1\ndate: 2026-10-20\n\nRob: SECOND transcript\n")
    old = time.time() - 3600
    os.utime(org_dir / "worklog.org", (old, old))  # otherwise the mtime guard (rightly) skips
    assert run(org_dir, fake, "daily").returncode == 0
    text = (org_dir / "worklog.org").read_text()
    assert text.count("*** meetings (auto)") == 2
    assert "** Second :meeting:auto:" in text  # the new transcript was digested, not the stale JSON reused
    assert run(org_dir, fake, "daily").returncode == 2  # inbox empty


def test_arxiv_usage_error_is_not_nothing_to_do(org):
    org_dir, fake = org
    assert run(org_dir, fake, "arxiv", "--", "--dry-run").returncode == 1


def test_chat_file_lands_as_chat_block(org):
    org_dir, fake = org
    (org_dir / "meetings" / "inbox" / "2026-10-21-slack-tron.txt").write_text(
        "title: Slack #tron\ndate: 2026-10-21\ntime: 09:00\nsource: slack\nkind: chat\nattendees: Rob Smith, Nick Tomasino\n\n"
        "Rob Smith: @Nick Tomasino can you look at the proof diff?\nNick Tomasino: yes, by Friday.\n")
    r = run(org_dir, fake, "daily")
    assert r.returncode == 0, r.stdout + r.stderr
    text = (org_dir / "worklog.org").read_text()
    assert "** Slack :chat:auto:\n*** Rob 1:1 :chat:auto:" in text  # fake claude keeps the fixture title; kind from the header
    assert text.count(":chat:auto:") == 2  # the day's group + the one conversation


# --- orchestration with a stub `uv` that records which script ran -------------------------

STUB_UV = '''#!/bin/bash
# run.sh calls: uv run --project DIR --quiet python DIR/scripts/<script> [args]; records "<script> args"
shift 5
script="$(basename "$1")"; shift
echo "$script $*" >> "$STUB_CALLS"
echo "stub-out $script"
var="STUB_EXIT_${script%.py}"
exit "${!var:-2}"
'''


@pytest.fixture
def stub_env(org_dir, tmp_path):
    uv = tmp_path / "uv"
    uv.write_text(STUB_UV)
    uv.chmod(0o755)
    calls = tmp_path / "calls.txt"
    (org_dir / "meetings" / "slack.yaml").write_text("channels: []\n")
    return org_dir, uv, calls


def run_stub(stub_env, *args, **exits):
    org_dir, uv, calls = stub_env
    env = {**os.environ, "MEETINGS_ORG_DIR": str(org_dir), "UV": str(uv), "STUB_CALLS": str(calls)}
    env.update({f"STUB_EXIT_{k}": str(v) for k, v in exits.items()})
    r = subprocess.run(["bash", str(SKILL / "scripts" / "run.sh"), *args], env=env, capture_output=True, text=True)
    lines = calls.read_text().splitlines() if calls.exists() else []
    calls.unlink(missing_ok=True)
    return r, lines


def test_daily_runs_done_sync_before_fetch(stub_env):
    r, calls = run_stub(stub_env, "daily")
    names = [c.split()[0] for c in calls]
    assert names[0] == "sync_done.py" and "fetch_slack.py" in names[1:]
    assert r.returncode == 2  # inbox empty


def test_daily_rewraps_the_ledger_after_landing(stub_env):
    """A landed digest may add a row whose WHO is wider than the table had room for; the run ends
    with `ledger.py --reformat` so every table is back within MAX_WIDTH. An empty inbox skips it."""
    org_dir, _, _ = stub_env
    (org_dir / "action-items.org").write_text("#+TITLE: Action items\n")
    r, calls = run_stub(stub_env, "daily")
    assert "ledger.py" not in [c.split()[0] for c in calls] and r.returncode == 2
    (org_dir / "meetings" / "inbox" / "2026-11-04-x.txt").write_text("Rob: hi\n")
    r, calls = run_stub(stub_env, "daily", normalize=0, digest=0, write_org=0, suggest=0, ledger=0)
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls[-2:] == ["ledger.py --reformat", "ledger.py --tidy"] and "write_org.py" in " ".join(calls)
    (org_dir / "meetings" / "inbox" / "2026-11-04-y.txt").write_text("Rob: hi\n")
    r, calls = run_stub(stub_env, "daily", normalize=0, digest=0, write_org=3)  # guard tripped: nothing landed
    assert "ledger.py" not in [c.split()[0] for c in calls] and r.returncode == 3


def test_daily_exit_3_when_done_sync_guard_trips(stub_env):
    r, calls = run_stub(stub_env, "daily", sync_done=3)
    assert r.returncode == 3
    assert [c.split()[0] for c in calls][0] == "sync_done.py" and "fetch_slack.py" in [c.split()[0] for c in calls]


def test_done_and_backfill_commands_dispatch(stub_env):
    r, calls = run_stub(stub_env, "done", "--dry-run", sync_done=0)
    assert calls == ["sync_done.py --dry-run"] and r.returncode == 0
    r, calls = run_stub(stub_env, "ledger-backfill", "--since", "2026-10-01", backfill_ledger=0)
    assert calls == ["backfill_ledger.py --since 2026-10-01"] and r.returncode == 0
    r, calls = run_stub(stub_env, "ledger", ledger=0)
    assert calls == ["ledger.py "] and r.returncode == 0
    r, calls = run_stub(stub_env, "ledger", "--reformat", ledger=0)
    assert calls == ["ledger.py --reformat"] and r.returncode == 0


def test_done_and_backfill_append_to_the_day_log(stub_env):
    org_dir, _, _ = stub_env
    r, _ = run_stub(stub_env, "done", sync_done=3)
    assert r.returncode == 3 and "stub-out sync_done.py" in r.stdout
    r, _ = run_stub(stub_env, "ledger-backfill", backfill_ledger=0)
    logs = list((org_dir / "meetings" / "logs").glob("*.log"))
    assert len(logs) == 1
    text = logs[0].read_text()
    assert "stub-out sync_done.py" in text and "stub-out backfill_ledger.py" in text
