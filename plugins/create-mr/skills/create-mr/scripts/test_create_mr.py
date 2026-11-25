"""Tests for the release features of create_mr.py. Run: python3 -m pytest scripts/test_create_mr.py"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import create_mr  # noqa: E402

RELEASE = {"label": "release/{release}", "listing_command": "echo '# {release}'", "listing_file": "docs/releases/{release}.md"}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def write_config(repo, **extra):
    folder = repo / "create-mr"
    folder.mkdir(exist_ok=True)
    (folder / "create-mr-config.json").write_text(json.dumps(extra))


def run(*argv):
    sys.argv = ["create_mr.py", *argv]
    return create_mr.main()


@pytest.mark.parametrize("bad", ["26.11", "v26.11.2", "26.11.2.1", "a.b.c", ""])
def test_bad_release_format(bad):
    with pytest.raises(argparse.ArgumentTypeError):
        create_mr.release_version(bad)
    with pytest.raises(SystemExit):
        run("release-listing", "--release", bad)


def test_missing_release_block_names_keys(repo):
    write_config(repo, release={"label": "x"})
    with pytest.raises(SystemExit) as exc:
        run("release-listing", "--release", "26.11.2")
    assert "listing_command, listing_file" in str(exc.value)


def test_listing_written_then_refuses_overwrite(repo, capsys):
    write_config(repo, release=RELEASE)
    assert run("release-listing", "--release", "26.11.2") == 0
    target = repo / "docs/releases/26.11.2.md"
    assert target.read_text() == "# 26.11.2\n"
    with pytest.raises(SystemExit):
        run("release-listing", "--release", "26.11.2")
    target.write_text("old")
    assert run("release-listing", "--release", "26.11.2", "--force") == 0
    assert target.read_text() == "# 26.11.2\n"


def test_failed_command_writes_nothing(repo):
    write_config(repo, release={**RELEASE, "listing_command": "echo partial; exit 3"})
    assert run("release-listing", "--release", "26.11.2") == 3
    assert not (repo / "docs/releases/26.11.2.md").exists()


def test_label_command_gitlab(repo, capsys):
    write_config(repo, release=RELEASE)
    subprocess.run(["git", "remote", "add", "origin", "git@gitlab.com:a/b.git"], cwd=repo, check=True)
    assert run("label", "--mr", "42", "--release", "26.11.2", "--dry-run") == 0
    assert "glab mr update 42 --label release/26.11.2" in capsys.readouterr().out


def test_compiled_paths_left_out_of_line_count(repo):
    def commit(name, lines):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n" * lines)
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name], cwd=repo, check=True)

    commit("README", 1)
    subprocess.run(["git", "branch", "base"], cwd=repo, check=True)
    commit("src/a.py", 10)
    commit("generated/schemas/b.py", 2000)
    assert create_mr.changed_lines(repo, "base") == (2010, 0)
    assert create_mr.changed_lines(repo, "base", ["generated/*"]) == (10, 2000)
