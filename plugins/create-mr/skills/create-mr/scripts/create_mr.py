#!/usr/bin/env python3
"""Gate, describe, and open a merge request for the current branch.

Subcommands (run from inside the target repo):
  create_mr.py test [--label LABEL] [--dry-run]
      Run the configured suites in order (unit, golden, accuracy). Stops at the first
      failure, writes create-mr/create-mr--failed-tests.md, and exits 1. On success, writes
      create-mr/create-mr--test-results.md.
  create_mr.py describe --summary FILE --review FILE --decisions FILE [--tests FILE]
      Assemble the MR description from the pieces the calling session produced and
      write it to the configured description file. Does not touch the remote.
  create_mr.py open [--title TITLE] [--draft] [--release X.Y.Z] [--dry-run]
      Push nothing and open the MR/PR for the current branch against the target branch,
      using the description file. Refuses unless the working tree is clean, the last test
      run was on HEAD, and (for diffs over 1000 lines) the description links to docs/diagrams/.
      Files matching the config's `compiled_paths` globs do not count toward the 1000.
      The assignee is the signed-in user; `reviewers` from the config are always added.
      Uses glab for GitLab remotes and gh for GitHub remotes.
      With --release X.Y.Z, also adds the release label (config `release.label`).
  create_mr.py label --mr IID --release X.Y.Z [--dry-run]
      Add the release label to an MR/PR that is already open (glab mr update / gh pr edit).
  create_mr.py release-listing --release X.Y.Z [--force] [--dry-run]
      Run the config's `release.listing_command` from the repo root and write its stdout to
      `release.listing_file`. Refuses to overwrite an existing file without --force, and writes
      nothing when the command fails.

Files live in create-mr/ at the repo root, which ignores itself. Config is
create-mr/create-mr-config.json (see examples/tron.create-mr.json). Keys: `target_branch`,
`description_file`, `suites`, `reviewers` and the optional `compiled_paths` (globs of
generated files left out of the diagram line count, e.g. "generated/*"). Commands in `suites` may contain {label}; the
label is required when a suite uses it. The optional `release` block (`label`, `listing_command`,
`listing_file`, each containing {release}) is required only when --release is given.
"""

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

OUTPUT_DIR = "create-mr"
CONFIG_NAME = "create-mr-config.json"
FAILED_FILE = "create-mr--failed-tests.md"
RESULTS_FILE = "create-mr--test-results.md"
DEFAULT_DESCRIPTION = "create-mr--description.md"
SUITE_ORDER = ["unit", "golden", "accuracy"]
OUTPUT_TAIL_LINES = 50
DIAGRAM_LINE_LIMIT = 1000
DIAGRAM_LINK = "docs/diagrams/"
RELEASE_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")
RELEASE_KEYS = ("label", "listing_command", "listing_file")


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def repo_root() -> Path:
    return Path(git("rev-parse", "--show-toplevel", cwd=Path.cwd()))


def output_dir(root: Path) -> Path:
    """Return the create-mr/ folder, creating it with a .gitignore that ignores everything in it."""
    folder = root / OUTPUT_DIR
    folder.mkdir(exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n")
    return folder


def out_file(root: Path, name: str) -> Path:
    return output_dir(root) / name


def load_config(root: Path) -> dict:
    path = root / OUTPUT_DIR / CONFIG_NAME
    if not path.exists():
        sys.exit(f"Error: {path} not found. Copy examples/tron.create-mr.json there and edit it for this repo.")
    return json.loads(path.read_text())


def release_version(value: str) -> str:
    """argparse type: a release string such as 26.11.2."""
    if not RELEASE_PATTERN.match(value):
        raise argparse.ArgumentTypeError(f"invalid release {value!r}: expected MAJOR.MINOR.PATCH digits, e.g. 26.11.2")
    return value


def release_settings(config: dict, release: str) -> dict:
    """Return the config's release block with {release} filled in; exit if keys are missing."""
    block = config.get("release") or {}
    missing = [key for key in RELEASE_KEYS if not block.get(key)]
    if missing:
        sys.exit(f"Error: --release needs a `release` block in {OUTPUT_DIR}/{CONFIG_NAME} with the key(s): "
                 f"{', '.join(missing)}. See examples/tron.create-mr.json.")
    return {key: block[key].replace("{release}", release) for key in RELEASE_KEYS}


def run_suite(name: str, command: str, cwd: Path, dry_run: bool) -> dict:
    """Run one suite through the shell (commands are repo config, not user input)."""
    if dry_run:
        print(f"[dry-run] {name}: {command}")
        return {"name": name, "command": command, "exit": None, "output": ""}
    print(f"[create-mr] running {name}: {command}", file=sys.stderr)
    proc = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True)
    output = (proc.stdout + proc.stderr).rstrip()
    return {"name": name, "command": command, "exit": proc.returncode, "output": output}


def branch_name(root: Path) -> str:
    """Return the checked-out branch, or '(detached)' for a detached HEAD."""
    name = git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    return "(detached)" if name == "HEAD" else name


def working_tree_changes(root: Path) -> list[str]:
    """Return one line per uncommitted path (gitignored files are not listed)."""
    return [line for line in git("status", "--porcelain", cwd=root).splitlines() if line.strip()]


def recorded_head(root: Path) -> str | None:
    """Return the HEAD that the last successful test run recorded, if any."""
    path = out_file(root, RESULTS_FILE)
    if not path.exists():
        return None
    match = re.search(r"\*\*HEAD:\*\* `([0-9a-f]+)`", path.read_text())
    return match.group(1) if match else None


def changed_lines(root: Path, target: str, compiled: list[str] = ()) -> tuple[int, int]:
    """Count inserted plus deleted lines from the target branch to HEAD.

    Returns (counted, compiled): lines in files matching a `compiled` glob are left out of the
    first count and reported in the second, since a recompile is not code a reviewer reads.
    Compares against origin/<target> when that ref exists, since the MR does.
    """
    try:
        base = git("rev-parse", "--verify", f"origin/{target}", cwd=root)
    except subprocess.CalledProcessError:
        base = target
    counted = skipped = 0
    for line in git("diff", "--numstat", f"{base}...HEAD", cwd=root).splitlines():
        added, deleted, path = line.split("\t", 2)
        if added == "-":  # binary files report "-"
            continue
        n = int(added) + int(deleted)
        if any(fnmatch.fnmatch(path, glob) for glob in compiled):
            skipped += n
        else:
            counted += n
    return counted, skipped


def signed_in_gitlab_user(root: Path) -> str:
    """Return the username of the glab-authenticated user."""
    proc = subprocess.run(["glab", "api", "user"], cwd=root, capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)["username"]


def write_failure(root: Path, head: str, result: dict, session_path: str) -> Path:
    tail = "\n".join(result["output"].splitlines()[-OUTPUT_TAIL_LINES:])
    body = f"""# Failed tests: {result['name']}

- **Suite:** {result['name']}
- **Command:** `{result['command']}`
- **Exit code:** {result['exit']}
- **Branch / HEAD:** `{branch_name(root)}` @ `{head}`
- **Active session:** {session_path or '(none)'}
- **Written:** {datetime.now().strftime('%Y-%m-%d %H:%M')}

## What to do next

Fix the failing {result['name']} suite in this session, then run `/create-mr` again.
The tests run in order, so a fix in one suite is confirmed by re-running from the top.

## Last {OUTPUT_TAIL_LINES} lines of output

```
{tail}
```
"""
    path = out_file(root, FAILED_FILE)
    path.write_text(body)
    return path


def cmd_test(args: argparse.Namespace) -> int:
    root = repo_root()
    config = load_config(root)
    suites = config.get("suites", {})
    head = git("rev-parse", "--short", "HEAD", cwd=root)
    results = []

    for name in SUITE_ORDER:
        if name not in suites:
            continue
        command = suites[name]
        if "{label}" in command and not args.label:
            sys.exit(f"Error: the {name} suite needs --label (its command uses {{label}}).")
        command = command.replace("{label}", args.label or "")
        result = run_suite(name, command, root, args.dry_run)
        results.append(result)
        if result["exit"] not in (None, 0):
            if not args.dry_run:
                failed = write_failure(root, head, result, args.session or "")
                print(f"[create-mr] {name} failed (exit {result['exit']}). Handoff written to {failed}", file=sys.stderr)
            return 1

    if args.dry_run:
        return 0
    changes = working_tree_changes(root)
    tree = f"dirty ({len(changes)} uncommitted paths; the results describe HEAD only)" if changes else "clean"
    lines = [f"- **HEAD:** `{head}`", f"- **Working tree:** {tree}",
             f"- **Run:** {datetime.now().strftime('%Y-%m-%d %H:%M')}", ""]
    lines += ["| Suite | Command | Result |", "|-------|---------|--------|"]
    lines += [f"| {r['name']} | `{r['command']}` | pass |" for r in results]
    results_path = out_file(root, RESULTS_FILE)
    results_path.write_text("\n".join(lines) + "\n")
    print(f"[create-mr] all {len(results)} suites passed. Results: {results_path}")
    return 0


def read_optional(path: str | None, fallback: str) -> str:
    if not path:
        return fallback
    return Path(path).read_text().strip()


def cmd_describe(args: argparse.Namespace) -> int:
    root = repo_root()
    config = load_config(root)
    summary = read_optional(args.summary, "(no summary provided)")
    review = read_optional(args.review, "(code review not run)")
    decisions = read_optional(args.decisions, "(no decisions recorded)")
    tests = read_optional(args.tests or str(out_file(root, RESULTS_FILE)), "(test results not recorded)")

    body = f"""## Summary

{summary}

## Decisions

Each decision records the question as posed, who answered it, the choices offered, and the
selection in bold. Review these for the reasoning behind the change, not the code.

{decisions}

## Code review

{review}

## Test results

{tests}
"""
    path = out_file(root, config.get("description_file", DEFAULT_DESCRIPTION))
    path.write_text(body)
    print(f"[create-mr] description written: {path}")
    return 0


def remote_host(root: Path) -> str:
    url = git("remote", "get-url", "origin", cwd=root)
    return "github" if "github.com" in url else "gitlab"


def cmd_open(args: argparse.Namespace) -> int:
    root = repo_root()
    config = load_config(root)
    target = config.get("target_branch", "main")
    description = out_file(root, config.get("description_file", DEFAULT_DESCRIPTION))
    if not description.exists():
        sys.exit(f"Error: {description} not found. Run `create_mr.py describe` first.")
    title = args.title or git("log", "-1", "--format=%s", cwd=root)
    branch = git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    head = git("rev-parse", "--short", "HEAD", cwd=root)

    changes = working_tree_changes(root)
    if changes:
        sys.exit(f"Error: {len(changes)} uncommitted path(s). Commit the MR's changes, then run `create_mr.py test` again.")
    tested = recorded_head(root)
    if tested is None:
        sys.exit(f"Error: no test results found ({RESULTS_FILE}). Run `create_mr.py test` first.")
    if tested != head:
        sys.exit(f"Error: the last test run was on {tested}, but HEAD is {head}. Run `create_mr.py test` again.")

    lines, compiled = changed_lines(root, target, config.get("compiled_paths", []))
    if lines > DIAGRAM_LINE_LIMIT and DIAGRAM_LINK not in description.read_text():
        excluded = f", not counting {compiled} in compiled_paths" if compiled else ""
        sys.exit(f"Error: this change is {lines} lines (over {DIAGRAM_LINE_LIMIT}{excluded}). Add an explainer diagram in "
                 f"{DIAGRAM_LINK} and link it in the description, then run `create_mr.py describe` again.")

    release_label = release_settings(config, args.release)["label"] if args.release else None

    reviewers = config.get("reviewers", [])
    if remote_host(root) == "github":
        command = ["gh", "pr", "create", "--base", target, "--head", branch, "--title", title,
                   "--body-file", str(description), "--assignee", "@me"]
        if reviewers:
            command += ["--reviewer", ",".join(reviewers)]
        if args.draft:
            command.append("--draft")
    else:
        command = ["glab", "mr", "create", "--source-branch", branch, "--target-branch", target,
                   "--title", title, "--description", description.read_text(), "--yes",
                   "--assignee", signed_in_gitlab_user(root)]
        if reviewers:
            command += ["--reviewer", ",".join(reviewers)]
        if args.draft:
            command.append("--draft")
    if release_label:
        command += ["--label", release_label]

    if args.dry_run:
        printable = [c if len(c) < 120 else f"<{len(c)} chars from {description.name}>" for c in command]
        print("[dry-run]", " ".join(printable))
        return 0
    proc = subprocess.run(command, cwd=root)
    return proc.returncode


def cmd_label(args: argparse.Namespace) -> int:
    root = repo_root()
    label = release_settings(load_config(root), args.release)["label"]
    if remote_host(root) == "github":
        command = ["gh", "pr", "edit", args.mr, "--add-label", label]
    else:
        command = ["glab", "mr", "update", args.mr, "--label", label]
    if args.dry_run:
        print("[dry-run]", " ".join(command))
        return 0
    return subprocess.run(command, cwd=root).returncode


def cmd_release_listing(args: argparse.Namespace) -> int:
    root = repo_root()
    settings = release_settings(load_config(root), args.release)
    path = root / settings["listing_file"]
    if path.exists() and not args.force:
        sys.exit(f"Error: {path} already exists. Pass --force to overwrite it.")
    command = settings["listing_command"]
    if args.dry_run:
        print(f"[dry-run] {command} > {path}")
        return 0
    print(f"[create-mr] running: {command}", file=sys.stderr)
    # Shell, like the suites: the command is repo config. stderr passes through to the terminal.
    proc = subprocess.run(command, shell=True, cwd=root, stdout=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        print(f"[create-mr] listing command failed (exit {proc.returncode}); nothing written.", file=sys.stderr)
        return proc.returncode
    if not proc.stdout.strip():
        print("[create-mr] listing command printed nothing; nothing written.", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(proc.stdout)
    print(f"[create-mr] release listing written: {path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_test = sub.add_parser("test")
    p_test.add_argument("--label", help="run label for suites that use {label} (for example the accuracy run)")
    p_test.add_argument("--session", help="path to the active session file, recorded in the failure handoff")
    p_test.add_argument("--dry-run", action="store_true", help="print the suite commands without running them")

    p_desc = sub.add_parser("describe")
    p_desc.add_argument("--summary", help="file with the MR summary")
    p_desc.add_argument("--review", help="file with the code-review findings")
    p_desc.add_argument("--decisions", help="file with `sessions.py decisions` output")
    p_desc.add_argument("--tests", help="file with test results (defaults to create-mr/create-mr--test-results.md)")

    p_open = sub.add_parser("open")
    p_open.add_argument("--title")
    p_open.add_argument("--draft", action="store_true")
    p_open.add_argument("--dry-run", action="store_true")
    p_open.add_argument("--release", type=release_version, help="release version (e.g. 26.11.2); adds the release label")

    p_label = sub.add_parser("label")
    p_label.add_argument("--mr", required=True, help="IID (GitLab) or number (GitHub) of the open MR/PR")
    p_label.add_argument("--release", type=release_version, required=True, help="release version, e.g. 26.11.2")
    p_label.add_argument("--dry-run", action="store_true")

    p_list = sub.add_parser("release-listing")
    p_list.add_argument("--release", type=release_version, required=True, help="release version, e.g. 26.11.2")
    p_list.add_argument("--force", action="store_true", help="overwrite an existing listing file")
    p_list.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()
    return {"test": cmd_test, "describe": cmd_describe, "open": cmd_open, "label": cmd_label,
            "release-listing": cmd_release_listing}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
