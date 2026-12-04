#!/usr/bin/env python3
"""Session note management for Claude Code sessions.

Usage:
  sessions.py next-number          — print next session number
  sessions.py init <folder>/<name> — create session file in folder, set as current
  sessions.py scan                 — print all session filenames + overviews
  sessions.py current              — print path to active session file
  sessions.py status-line          — print "<project>/<session>" for statusline use (silent, no announce)
  sessions.py switch <n>           — switch current session to number n
  sessions.py resume <n>           — re-open an ended session, add Resumed timestamp
  sessions.py end                  — end current session (add footer, clear pointer)
  sessions.py merge <src> <tgt>    — append all turns from src into tgt, renumber, switch to tgt, delete src
                                     (src/tgt may each carry a <proj>/ prefix for cross-project moves)
  sessions.py merge <src> <tgt> --keep  — same but keep source file
  sessions.py flush                — process pending turn immediately (no stdin; used before switch/end)
  sessions.py stop-hook            — process pending turn (called by Stop hook)
  sessions.py detect-project       — print auto-detected project name and sessions dir
  sessions.py sessions-dir         — print the current sessions dir path
  sessions.py pending-path         — print the full path to the pending turn file for this session
  sessions.py list-projects        — list all projects in sessions root
  sessions.py list-sessions <proj> — list all sessions in a project
  sessions.py capture <proj> <name> <overview> — create session in <proj> with overview
  sessions.py capture-path <proj> <name>       — return target path without creating file
  sessions.py read-transcript [<session-id>]   — parse session JSONL into structured JSON
  sessions.py summarize [spec]     — emit turn data for Claude to synthesize as a git-commit summary
                                     spec: none=overview, a-b=range, -n=last n, YYYY-MM-DD=since date,
                                     groups=outline of H1 turn groups (title, summary, turn range)
  sessions.py set-sessions-dir <dir> — create project folder in sessions_root, set as active for this session
  sessions.py set-project <dir>    — alias for set-sessions-dir

Project routing:
  scan, switch, resume, merge, and summarize accept an optional project prefix,
  parsed the same way as `init <proj>/<session>`:
    sessions.py scan <proj>               — scan a specific project (read-only, does not change active project)
    sessions.py list-sessions <proj>      — alias for `scan <proj>`
    sessions.py switch <proj>/<n>         — switch within <proj> and make it the active project
    sessions.py resume <proj>/<n>         — resume within <proj> and make it the active project
    sessions.py merge <sproj>/<src> <tproj>/<tgt>  — cross-project merge; each side's <proj>/ is
                                                     independent and optional (falls back to the active
                                                     project). Active project follows the target.
    sessions.py summarize <proj>/<spec>   — summarize the active session of <proj> (read-only)
  Write commands (switch/resume/merge) persist the project prefix as the active project;
  read commands (scan/list-sessions/summarize) only view it. Every user-facing command
  prints the resolved active project to stderr before running.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

CONFIG_PATH = Path.home() / ".claude/skills/sessions/config.yaml"


def load_config() -> dict:
    """Parse config.yaml without requiring PyYAML."""
    if not CONFIG_PATH.exists():
        return {}
    config = {}
    current_section = None
    for line in CONFIG_PATH.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line[:1] in (" ", "\t"):
            # Indented — belongs to current section
            if current_section is not None and ":" in stripped:
                key, _, value = stripped.partition(":")
                if current_section not in config:
                    config[current_section] = {}
                config[current_section][key.strip()] = value.strip()
        else:
            if ":" in stripped:
                key, _, value = stripped.partition(":")
                key, value = key.strip(), value.strip()
                if value:
                    config[key] = value
                    current_section = None
                else:
                    current_section = key
    return config


def get_project_name(config: dict | None = None) -> str:
    """Detect project name from git repo; apply aliases from config."""
    if config is None:
        config = load_config()
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
        )
        common_dir = result.stdout.strip()
        common_path = Path(common_dir)
        if not common_path.is_absolute():
            common_path = (Path.cwd() / common_path).resolve()
        # common_path is the .git dir; its parent is the repo root
        name = common_path.parent.name
    except Exception:
        name = Path.cwd().name

    aliases = config.get("project_aliases", {})
    if isinstance(aliases, dict):
        name = aliases.get(name, name)

    return name


def get_sessions_root() -> Path:
    config = load_config()
    return Path(config.get("sessions_root", "~/sessions")).expanduser()


def _project_override_filename(session_id: str = "") -> str:
    """Return the project-override pointer filename scoped to the given session (or env var)."""
    if not session_id:
        session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    return f".current-project-{session_id}" if session_id else ".current-project"


def get_sessions_dir(session_id: str = "") -> Path:
    config = load_config()
    sessions_root = Path(config.get("sessions_root", "~/sessions")).expanduser()
    override_file = sessions_root / _project_override_filename(session_id)
    if override_file.exists():
        project = override_file.read_text().strip()
    else:
        project = get_project_name(config)
    sessions_dir = sessions_root / project
    sessions_dir.mkdir(parents=True, exist_ok=True)
    return sessions_dir


def set_project(name: str) -> Path:
    """Create a project folder in sessions_root and set it as active for this session."""
    sessions_root = get_sessions_root()
    project_dir = sessions_root / name
    project_dir.mkdir(parents=True, exist_ok=True)
    (sessions_root / _project_override_filename()).write_text(name)
    return project_dir


def split_project(arg: str) -> "tuple[str | None, str]":
    """Split a '<proj>/<rest>' argument into (proj, rest).

    Returns (None, arg) when there is no slash. A trailing slash (`proj/`) yields
    an empty rest string, which callers treat as "no session/spec given".
    """
    if arg and "/" in arg:
        proj, _, rest = arg.partition("/")
        return (proj or None), rest
    return None, arg


def project_sessions_dir(proj: str) -> Path:
    """Return the sessions dir for an explicit project, for read-only viewing.

    Does NOT create the directory or persist the active-project pointer — a typo'd
    project name simply globs empty rather than leaving a stray folder behind.
    """
    return get_sessions_root() / proj


def announce_project(sessions_dir: Path):
    """Print the resolved active project to stderr (never stdout, to keep contracts clean)."""
    print(f"[sessions] active project: {sessions_dir.name}  →  {sessions_dir}", file=sys.stderr)


def _pending_filename(session_id: str = "") -> str:
    """Return the pending turn filename scoped to the given session (or env var)."""
    if not session_id:
        session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    return f".pending-turn-{session_id}.json" if session_id else ".pending-turn.json"


def _current_session_filename(session_id: str = "") -> str:
    """Return the current-session pointer filename scoped to the given session (or env var)."""
    if not session_id:
        session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    return f".current-session-{session_id}" if session_id else ".current-session"


def next_number(sessions_dir: Path) -> int:
    files = list(sessions_dir.glob("[0-9]*.md"))
    if not files:
        return 1
    nums = []
    for f in files:
        m = re.match(r"^(\d+)", f.name)
        if m:
            nums.append(int(m.group(1)))
    return max(nums) + 1 if nums else 1


def get_current_session(sessions_dir: Path, session_id: str = "") -> "Path | None":
    state_file = sessions_dir / _current_session_filename(session_id)
    if not state_file.exists():
        return None
    session_path = Path(state_file.read_text().strip())
    return session_path if session_path.exists() else None


def init_session(sessions_dir: Path, name: str) -> Path:
    num = next_number(sessions_dir)
    filename = f"{num}-{name}.md"
    session_path = sessions_dir / filename
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    title = name.replace("-", " ").title()

    session_path.write_text(
        f"# {title}\n\n"
        f"## Overview\n\n"
        f"*Session in progress...*\n\n"
        f"---\n\n"
        f"*Started: {now}*\n"
    )
    (sessions_dir / _current_session_filename()).write_text(str(session_path))
    return session_path


def end_session(session_path: Path, sessions_dir: Path, session_id: str = ""):
    """Append ended timestamp and clear current session pointer."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    content = session_path.read_text()
    session_path.write_text(content.rstrip() + f"\n\n---\n\n*Ended: {now}*\n")
    (sessions_dir / _current_session_filename(session_id)).unlink(missing_ok=True)


def resume_session(sessions_dir: Path, target: str) -> Path:
    """Re-open an ended session: set as current and append a Resumed timestamp."""
    files = list(sessions_dir.glob("[0-9]*.md"))
    matched = None
    for f in files:
        if re.match(rf"^{re.escape(target)}[-.]", f.name) or f.name == target:
            matched = f
            break
    if not matched:
        for f in files:
            if target in f.name:
                matched = f
                break
    if not matched:
        raise ValueError(f"No session matching '{target}'")

    (sessions_dir / _current_session_filename()).write_text(str(matched))
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    content = matched.read_text()
    matched.write_text(content.rstrip() + f"\n\n---\n\n*Resumed: {now}*\n")
    return matched


def switch_session(sessions_dir: Path, target: str) -> Path:
    """Switch current session to the one matching target number or slug."""
    files = list(sessions_dir.glob("[0-9]*.md"))
    # Exact number prefix match first
    for f in files:
        if re.match(rf"^{re.escape(target)}[-.]", f.name) or f.name == target:
            (sessions_dir / _current_session_filename()).write_text(str(f))
            return f
    # Partial slug match
    for f in files:
        if target in f.name:
            (sessions_dir / _current_session_filename()).write_text(str(f))
            return f
    raise ValueError(f"No session matching '{target}'")


def get_turn_count(session_path: Path) -> int:
    content = session_path.read_text()
    return len(re.findall(r"^## Turn \d+", content, re.MULTILINE))


# --- Turn groups -----------------------------------------------------------------------------
# A group is an H1 that summarizes the one or more `## Turn` blocks that follow it, up to the
# next group. It always sits after a `---` divider (so merge/decisions regexes that stop at
# `\n---` never swallow it) and carries its turn range, which is recomputed from the file:
#
#   ---
#
#   # <title> (Turns 3–6)
#
#   <one-line summary>
#
#   ## Turn 3 — 2026-12-04 00:48
#
# The session title is also an H1, but it never carries a `(Turn …)` suffix, so it never matches.
GROUP_RE = re.compile(r"^# (?P<title>.+?) \(Turns? (?P<a>\d+)(?:[–-](?P<b>\d+))?\)[ \t]*$", re.MULTILINE)
TURN_RE = re.compile(r"^## Turn (\d+) — (.+)$", re.MULTILINE)


def _range_label(nums: list) -> str:
    if not nums:
        return ""
    a, b = min(nums), max(nums)
    return f"(Turn {a})" if a == b else f"(Turns {a}–{b})"


def format_group_heading(title: str, summary: str, turn_num: int) -> str:
    """Divider + H1 group heading + one-line summary, opening a group at turn_num."""
    md = f"\n---\n\n# {title.strip()} {_range_label([turn_num])}\n\n"
    if summary and summary.strip():
        md += f"{summary.strip()}\n"
    return md


def normalize_group_ranges(content: str) -> str:
    """Rewrite every group heading's `(Turns a–b)` from the turns that actually follow it."""
    groups = list(GROUP_RE.finditer(content))
    if not groups:
        return content
    out, pos = [], 0
    for i, g in enumerate(groups):
        end = groups[i + 1].start() if i + 1 < len(groups) else len(content)
        nums = [int(m.group(1)) for m in TURN_RE.finditer(content, g.end(), end)]
        label = _range_label(nums)
        out.append(content[pos:g.start()])
        out.append(f"# {g.group('title')} {label}" if label else g.group(0))
        pos = g.end()
    out.append(content[pos:])
    return "".join(out)


def parse_groups(content: str) -> list:
    """Return groups in order: {title, summary, turns:[nums], range}. Turns before the first
    group (legacy files, or a session that never opened one) are reported with title None."""
    groups = list(GROUP_RE.finditer(content))
    turns = [(int(m.group(1)), m.start()) for m in TURN_RE.finditer(content)]
    result = []
    first = groups[0].start() if groups else len(content)
    pre = [n for n, s in turns if s < first]
    if pre:
        result.append({"title": None, "summary": "", "turns": pre, "range": _range_label(pre)})
    for i, g in enumerate(groups):
        end = groups[i + 1].start() if i + 1 < len(groups) else len(content)
        inside = [(n, s) for n, s in turns if g.end() <= s < end]
        nums = [n for n, _ in inside]
        summary = content[g.end():inside[0][1] if inside else end].strip()
        summary = re.sub(r"\n+---\s*$", "", summary).strip()
        result.append({"title": g.group("title"), "summary": summary, "turns": nums, "range": _range_label(nums)})
    return result


_TRAILER_RE = re.compile(
    r"(?:\n+---[ \t]*"                                     # a divider, optionally followed by
    r"(?:\n+\*(?:Resumed|Ended|Started|Merged)[^\n]*\*)?"  #   a lifecycle footer, and/or
    r"(?:\n+# [^\n]+\(Turns? [^\n]+\)[ \t]*"               #   a group heading
    r"(?:\n+(?!## Turn )[^\n]+)*)?"                        #   with its summary paragraph
    r"[ \t]*)+\s*\Z"
)


def _trim_turn_block(block: str) -> str:
    """Drop dividers, lifecycle footers and the next group's heading from the end of a turn block."""
    return _TRAILER_RE.sub("", block).strip()


def scan_overviews(sessions_dir: Path) -> list:
    files = sorted(
        sessions_dir.glob("[0-9]*.md"),
        key=lambda f: int(m.group(1)) if (m := re.match(r"^(\d+)", f.name)) else 0,
    )
    results = []
    for f in files:
        content = f.read_text()
        m = re.search(r"## Overview\n+(.*?)(?:\n---|\n## |\Z)", content, re.DOTALL)
        overview = m.group(1).strip() if m else "(no overview)"
        results.append({"file": f.name, "overview": overview})
    return results


def format_decision_markdown(decision) -> str:
    """Render one decision. A plain string is a legacy one-line decision; a dict is a structured
    record of the question as posed, who answered it, the choices offered, and the selection."""
    if isinstance(decision, str):
        return f"- {decision}\n"

    answered_by = decision.get("answered_by", "")
    if answered_by not in ("human", "agent"):
        print(f"[sessions] decision answered_by should be 'human' or 'agent', got {answered_by!r}", file=sys.stderr)

    answered_label = answered_by.capitalize() if answered_by else "Unspecified"
    md = f"- Question: {decision.get('question', '')} ({answered_label})\n"

    choices = decision.get("choices", [])
    selected = decision.get("selected", [])
    selected = set(selected) if isinstance(selected, list) else ({selected} if selected else set())
    for c in choices:
        if c in selected:
            md += f"  - [x] **{c}**\n"
        else:
            md += f"  - [ ] {c}\n"
    free_text = [s for s in selected if s not in choices]
    for s in free_text:
        md += f"  - Answer: **{s}**\n"

    if decision.get("rationale"):
        md += f"  - Rationale: {decision['rationale']}\n"
    return md


def format_prompt(prompt: str) -> str:
    """Keep the prompt verbatim, but fence it when it contains lines that would read as session
    structure (an H1/H2 heading or a `---` divider). The fence is one backtick longer than any
    backtick run inside the prompt, so prompts that contain code fences survive intact."""
    if not re.search(r"^(#{1,2} |---\s*$)", prompt, re.MULTILINE):
        return prompt
    longest = max((len(m) for m in re.findall(r"`+", prompt)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}markdown\n{prompt.rstrip()}\n{fence}"


def format_turn_markdown(turn_data: dict, turn_num: int) -> str:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    md = f"\n## Turn {turn_num} — {ts}\n\n"

    if turn_data.get("prompt"):
        md += f"### Prompt\n\n{format_prompt(turn_data['prompt'])}\n\n"

    if turn_data.get("summary"):
        md += f"### Summary\n\n{turn_data['summary']}\n\n"

    files = turn_data.get("files_changed", [])
    if files:
        md += "### Files Changed\n\n| File | Action |\n|------|--------|\n"
        for f in files:
            if isinstance(f, dict):
                md += f"| `{f['path']}` | {f.get('action', 'modified')} |\n"
            else:
                md += f"| `{f}` | modified |\n"
        md += "\n"

    decisions = turn_data.get("decisions", [])
    if decisions:
        md += "### Decisions\n\n"
        for d in decisions:
            md += format_decision_markdown(d)
        md += "\n"

    errors = turn_data.get("errors_blockers", [])
    if errors:
        md += "### Errors/Blockers\n\n"
        for e in errors:
            md += f"- {e}\n"
        md += "\n"

    return md


def append_turn(session_path: Path, turn_data: dict):
    content = session_path.read_text()
    turn_num = get_turn_count(session_path) + 1

    if turn_data.get("overview"):
        new_overview = turn_data["overview"]
        content = re.sub(
            r"(## Overview\n+).*?(\n---|\n## Turn|\Z)",
            lambda m: f"{m.group(1)}{new_overview}\n\n{m.group(2)}",
            content,
            flags=re.DOTALL,
            count=1,
        )

    turn_md = format_turn_markdown(turn_data, turn_num)
    group = turn_data.get("group")
    if isinstance(group, dict) and group.get("title"):
        turn_md = format_group_heading(group["title"], group.get("summary", ""), turn_num) + turn_md
    # No `group` field: the turn joins the current group (if any); its range is widened below.
    session_path.write_text(normalize_group_ranges(content.rstrip() + "\n" + turn_md))


def adopt_current_session(sessions_dir: Path, session_id: str = "") -> "tuple[Path | None, str]":
    """Return (current session, warning) for this session ID, recovering from an ID change.

    Claude Code can change CLAUDE_CODE_SESSION_ID mid-conversation, which orphans the
    ID-scoped `.current-session-<id>` pointer. When this ID has no live pointer, adopt the
    most recently written pointer in the same project and copy it to this ID, so turns keep
    landing in the session the conversation was using. The warning is "" when nothing was
    adopted.
    """
    current = get_current_session(sessions_dir, session_id)
    if current:
        return current, ""
    own = sessions_dir / _current_session_filename(session_id)
    pointers = sorted(
        (p for p in sessions_dir.glob(".current-session*") if p != own),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for pointer in pointers:
        target = Path(pointer.read_text().strip())
        if target.exists():
            own.write_text(str(target))
            return target, (
                f"sessions: no session pointer for this session ID (it may have changed); "
                f"continuing {target.name} from {pointer.name}"
            )
    return None, ""


def orphan_pending(pending_path: Path, session_id: str = "") -> Path:
    """Set aside a pending turn that could not be written, instead of deleting it."""
    sid = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID", "") or "nosession"
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    orphan = pending_path.with_name(f".orphan-turn-{sid}-{ts}.json")
    pending_path.rename(orphan)
    return orphan


def process_pending(sessions_dir: Path, session_id: str = "") -> "tuple[Path | None, list]":
    """Append this session's pending turn to its current session.

    Returns (session written to or None, warnings). A turn is only ever deleted after it
    has been appended; otherwise it is kept as `.orphan-turn-*.json` and a warning names it.
    """
    pending_path = sessions_dir / _pending_filename(session_id)
    if not pending_path.exists():
        return None, []
    session_path, warning = adopt_current_session(sessions_dir, session_id)
    warnings = [warning] if warning else []
    if not session_path:
        orphan = orphan_pending(pending_path, session_id)
        warnings.append(f"sessions: no active session; turn kept in {orphan}")
        return None, warnings
    try:
        turn_data = json.loads(pending_path.read_text())
        do_end = turn_data.pop("session_end", False)
        append_turn(session_path, turn_data)
    except Exception as e:
        orphan = orphan_pending(pending_path, session_id)
        warnings.append(f"sessions: failed to write turn ({e}); turn kept in {orphan}")
        return None, warnings
    pending_path.unlink(missing_ok=True)
    if do_end:
        end_session(session_path, sessions_dir, session_id)
    return session_path, warnings


def flush_pending(sessions_dir: Path):
    """Process pending turn immediately without stdin (used before switch/end)."""
    session_path, warnings = process_pending(sessions_dir)
    for w in warnings:
        print(w, file=sys.stderr)
    return session_path


def run_stop_hook():
    """Called by the Stop hook: read session_id from stdin, process pending turn."""
    try:
        hook_data = json.load(sys.stdin)
        # Prefer session_id from hook payload; fall back to env if hook doesn't provide it
        session_id = hook_data.get("session_id", "") or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    except Exception:
        session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "")

    sessions_dir = get_sessions_dir(session_id)
    _, warnings = process_pending(sessions_dir, session_id)
    print(json.dumps({"systemMessage": "\n".join(warnings)} if warnings else {}))


def capture_path(project: str, name: str) -> Path:
    """Return the path for the next session file in a project without creating it."""
    config = load_config()
    sessions_root_str = config.get("sessions_root", "~/sessions")
    sessions_root = Path(sessions_root_str).expanduser()
    sessions_dir = sessions_root / project
    sessions_dir.mkdir(parents=True, exist_ok=True)
    num = next_number(sessions_dir)
    return sessions_dir / f"{num}-{name}.md"


def read_transcript(session_id: str) -> dict:
    """Parse ~/.claude/projects/*/*<session-id>.jsonl into a structured conversation."""
    projects_dir = Path.home() / ".claude/projects"
    jsonl_path = None
    for proj_dir in projects_dir.iterdir():
        if proj_dir.is_dir():
            candidate = proj_dir / f"{session_id}.jsonl"
            if candidate.exists():
                jsonl_path = candidate
                break

    if not jsonl_path:
        return {"error": f"No transcript found for session {session_id}"}

    entries = []
    with open(jsonl_path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    pass

    title = next((e.get("aiTitle") for e in entries if e.get("type") == "ai-title"), None)

    _SKIP_PREFIXES = (
        "<local-command-caveat>",
        "<command-name>",
        "<local-command-stdout>",
        "<system-reminder>",
    )

    turns = []
    files_changed: dict[str, str] = {}

    for e in entries:
        if e.get("isSidechain"):
            continue

        if e.get("type") == "user" and not e.get("isMeta"):
            content = e["message"]["content"]
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = " ".join(p.get("text", "") for p in content if p.get("type") == "text")
            else:
                continue
            text = text.strip()
            if not text or any(text.startswith(p) for p in _SKIP_PREFIXES):
                continue
            turns.append({"role": "user", "text": text})

        elif e.get("type") == "assistant":
            content = e["message"].get("content", [])
            text = " ".join(p.get("text", "") for p in content if p.get("type") == "text")
            for block in content:
                if block.get("type") == "tool_use":
                    inp = block.get("input", {})
                    tool = block.get("name", "")
                    if tool == "Edit":
                        files_changed[inp.get("file_path", "")] = "edited"
                    elif tool == "Write":
                        files_changed[inp.get("file_path", "")] = "created"
                    elif tool == "Bash":
                        cmd = inp.get("command", "")
                        # crude: pick up explicit rm/mv
                        if "rm " in cmd:
                            files_changed["(bash rm)"] = "deleted"
            if text.strip():
                turns.append({"role": "assistant", "text": text.strip()})

    files_changed.pop("", None)

    return {
        "session_id": session_id,
        "title": title,
        "turns": turns,
        "files_changed": [{"path": k, "action": v} for k, v in files_changed.items()],
    }


def _find_session(sessions_dir: Path, target: str) -> Path:
    """Find a session file by number prefix, exact name, or slug fragment."""
    files = list(sessions_dir.glob("[0-9]*.md"))
    for f in files:
        if re.match(rf"^{re.escape(target)}[-.]", f.name) or f.name == target:
            return f
    for f in files:
        if target in f.name:
            return f
    raise ValueError(f"No session matching '{target}'")


def merge_sessions(
    source_dir: Path,
    source: str,
    target_dir: Path,
    target: str,
    keep_source: bool = False,
) -> tuple[Path, Path]:
    """Append all turns from source into target, renumber them, switch current to target.

    Source and target may live in different projects (different dirs), which is how
    turns logged into the wrong project folder get moved into the right one.
    """
    source_path = _find_session(source_dir, source)
    target_path = _find_session(target_dir, target)

    if source_path == target_path:
        raise ValueError("Source and target are the same session")

    source_content = source_path.read_text()

    # Turn blocks are trimmed of trailing dividers/footers/next-group headings by parse_turns;
    # groups carry over with their headings and are renumbered with the turns they hold.
    source_turns = {t["num"]: t for t in parse_turns(source_content)}
    source_groups = parse_groups(source_content)

    target_content = target_path.read_text()

    # Strip trailing "--- *Ended: ...*" footer so appended turns integrate cleanly
    target_content = re.sub(r'\n\n---\n\n\*Ended:[^\n]*\n?$', '', target_content)

    existing_count = len(re.findall(r'^## Turn \d+', target_content, re.MULTILINE))

    target_has_groups = bool(GROUP_RE.search(target_content))
    new_content = target_content.rstrip()
    new_num = existing_count
    for group in source_groups:
        title, summary = group["title"], group["summary"]
        if title is None and target_has_groups:
            # Ungrouped source turns would otherwise silently widen the target's last group.
            title, summary = f"Merged from {source_dir.name}/{source_path.stem}", ""
        if title and group["turns"]:
            new_content += "\n" + format_group_heading(title, summary, new_num + 1).rstrip()
        for num in group["turns"]:
            new_num += 1
            t = source_turns[num]
            new_content += f"\n\n## Turn {new_num} — {t['timestamp']}\n\n{t['block']}"

    target_path.write_text(normalize_group_ranges(new_content.rstrip() + "\n"))
    (target_dir / _current_session_filename()).write_text(str(target_path))

    if not keep_source:
        source_path.unlink()

    return source_path, target_path


def list_projects() -> list:
    """List all projects in the sessions root."""
    config = load_config()
    sessions_root_str = config.get("sessions_root", "~/sessions")
    sessions_root = Path(sessions_root_str).expanduser()

    if not sessions_root.exists():
        return []

    projects = [d.name for d in sessions_root.iterdir() if d.is_dir()]
    return sorted(projects)


def parse_turns(content: str) -> list:
    """Extract all turns from session markdown content as structured dicts."""
    turns = []
    matches = list(TURN_RE.finditer(content))
    for i, match in enumerate(matches):
        num = int(match.group(1))
        timestamp = match.group(2).strip()
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(content)
        block = _trim_turn_block(content[start:end])
        turns.append({"num": num, "timestamp": timestamp, "block": block})
    return turns


def _parse_summarize_spec(spec: str | None) -> tuple:
    """Parse a summarize argument. Returns (mode, value).

    Modes: 'overview', 'range' (a,b), 'date' str, None on error.
    For range: a or b may be None. -n means last n turns (a=None, b=n).
    """
    if not spec:
        return ("overview", None)
    if spec == "groups":
        return ("groups", None)
    if re.match(r"^\d{4}-\d{2}-\d{2}$", spec):
        return ("date", spec)
    m = re.match(r"^(\d*)-(\d*)$", spec)
    if m:
        a = int(m.group(1)) if m.group(1) else None
        b = int(m.group(2)) if m.group(2) else None
        return ("range", (a, b))
    return (None, None)


def summarize_session(sessions_dir: Path, spec: str | None) -> str:
    """Emit session data for a given spec so Claude can synthesize a git-commit summary."""
    session_path = get_current_session(sessions_dir)
    if not session_path:
        return (
            f"Error: No active session in project '{sessions_dir.name}'. "
            f"summarize reads the current session of a project; switch/resume into one first, "
            f"or run summarize without a <proj>/ prefix to use the active project."
        )

    content = session_path.read_text()
    mode, value = _parse_summarize_spec(spec)

    if mode == "overview":
        m = re.search(r"## Overview\n+(.*?)(?:\n---|\n## |\Z)", content, re.DOTALL)
        return m.group(1).strip() if m else "(no overview)"

    if mode == "groups":
        return json.dumps({"session": session_path.stem, "groups": parse_groups(content)}, indent=2)

    turns = parse_turns(content)
    group_of = {n: g["title"] for g in parse_groups(content) for n in g["turns"]}
    for t in turns:
        t["group"] = group_of.get(t["num"])

    if mode == "range":
        a, b = value
        if a is None and b is not None:
            selected = turns[-b:]
            range_desc = f"last {b} turns"
        elif a is not None and b is None:
            selected = [t for t in turns if t["num"] >= a]
            range_desc = f"turns {a}+"
        elif a is not None and b is not None:
            selected = [t for t in turns if a <= t["num"] <= b]
            range_desc = f"turns {a}-{b}"
        else:
            selected = turns
            range_desc = "all turns"
    elif mode == "date":
        date_cutoff = datetime.strptime(value, "%Y-%m-%d")
        selected = []
        for t in turns:
            try:
                ts = datetime.strptime(t["timestamp"], "%Y-%m-%d %H:%M")
                if ts >= date_cutoff:
                    selected.append(t)
            except ValueError:
                pass
        range_desc = f"since {value}"
    else:
        return f"Error: unrecognized argument '{spec}'"

    if not selected:
        return f"(no turns found for {range_desc})"

    return json.dumps(
        {"session": session_path.stem, "range_desc": range_desc, "turns": selected},
        indent=2,
    )


def decisions_markdown(sessions_dir: Path, spec: str | None) -> str:
    """Emit only the Decisions blocks of the selected turns, as markdown for an MR description.

    Reuses summarize's spec parsing. Turns without decisions are skipped.
    """
    out = summarize_session(sessions_dir, spec or "0-")
    if not out.startswith("{"):
        return out  # an error or a 'no turns' message from summarize

    sections = []
    for turn in json.loads(out)["turns"]:
        m = re.search(r"### Decisions\n\n(.*?)(?=\n### |\n---|\Z)", turn["block"], re.DOTALL)
        if m and m.group(1).strip():
            sections.append(f"## Turn {turn['num']} — {turn['timestamp']}\n\n{m.group(1).strip()}")
    return "\n\n".join(sections) if sections else "(no decisions recorded)"


def capture_session(project: str, name: str, overview: str) -> Path:
    """Create a new session in a specific project with overview from stdin."""
    config = load_config()
    sessions_root_str = config.get("sessions_root", "~/sessions")
    sessions_root = Path(sessions_root_str).expanduser()
    sessions_dir = sessions_root / project
    sessions_dir.mkdir(parents=True, exist_ok=True)

    num = next_number(sessions_dir)
    filename = f"{num}-{name}.md"
    session_path = sessions_dir / filename
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    title = name.replace("-", " ").title()

    session_path.write_text(
        f"# {title}\n\n"
        f"## Overview\n\n"
        f"{overview}\n\n"
        f"---\n\n"
        f"*Captured: {now}*\n"
    )
    activate_session(proj=project, session_path=session_path)
    return session_path


def activate_session(proj: str, session_path: Path):
    """Make a captured session the current session of its project and the active project."""
    project_dir = project_sessions_dir(proj)
    (project_dir / _current_session_filename()).write_text(str(session_path))
    set_project(proj)  # the captured session's project becomes active, as with resume


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    cmd = sys.argv[1]
    sessions_dir = get_sessions_dir()

    # Machine-facing helpers have strict stdout contracts and/or run every turn;
    # everything else is user-facing and announces the resolved active project.
    _SILENT_CMDS = {
        "stop-hook", "pending-path", "next-number", "sessions-dir",
        "read-transcript", "capture-path", "flush", "status-line",
    }
    if cmd not in _SILENT_CMDS:
        announce_project(sessions_dir)

    if cmd == "next-number":
        print(next_number(sessions_dir))

    elif cmd == "init":
        if len(sys.argv) < 3:
            print("Error: init requires a session name")
            sys.exit(1)
        sessions_root = get_sessions_root()
        if len(sys.argv) >= 4:
            # init <dir> <name>
            folder, name = sys.argv[2], sys.argv[3]
            target_dir = sessions_root / folder
            target_dir.mkdir(parents=True, exist_ok=True)
            (sessions_root / _project_override_filename()).write_text(folder)
        elif "/" in sys.argv[2]:
            # init <dir>/<name>
            folder, _, name = sys.argv[2].partition("/")
            target_dir = sessions_root / folder
            target_dir.mkdir(parents=True, exist_ok=True)
            (sessions_root / _project_override_filename()).write_text(folder)
        else:
            # init <name> — uses auto-detected or previously set project
            target_dir = sessions_dir
            name = sys.argv[2]
        path = init_session(target_dir, name)
        print(f"Created: {path}")

    elif cmd in ("scan", "list-sessions"):
        # Optional bare project name (read-only view; does not change active project).
        if len(sys.argv) >= 3:
            proj = sys.argv[2].rstrip("/")
            op_dir = project_sessions_dir(proj)
        else:
            op_dir = sessions_dir
        print(f"Project: {op_dir.name} ({op_dir})")
        results = scan_overviews(op_dir)
        if not results:
            print("No prior sessions found.")
        else:
            for r in results:
                print(f"\n### {r['file']}\n{r['overview']}")

    elif cmd == "current":
        session = get_current_session(sessions_dir)
        if not session:
            print("No active session")
        else:
            content = session.read_text()
            m = re.search(r"## Overview\n+(.*?)(?:\n---|\n## |\Z)", content, re.DOTALL)
            overview = m.group(1).strip() if m else "(no overview)"
            print(f"File: {session}\n\n{overview}")

    elif cmd == "status-line":
        session = get_current_session(sessions_dir)
        print(f"{sessions_dir.name}/{session.stem}" if session else sessions_dir.name)

    elif cmd == "flush":
        result = flush_pending(sessions_dir)
        print(f"Flushed to: {result}" if result else "Nothing to flush.")

    elif cmd == "resume":
        if len(sys.argv) < 3:
            print("Error: resume requires a session number or slug")
            sys.exit(1)
        proj, target = split_project(sys.argv[2])
        op_dir = (get_sessions_root() / proj) if proj else sessions_dir
        try:
            path = resume_session(op_dir, target)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        if proj:
            set_project(proj)  # persist the active project only after the resume succeeds
        print(f"Resumed: {path}")

    elif cmd == "switch":
        if len(sys.argv) < 3:
            print("Error: switch requires a session number or slug")
            sys.exit(1)
        proj, target = split_project(sys.argv[2])
        op_dir = (get_sessions_root() / proj) if proj else sessions_dir
        try:
            path = switch_session(op_dir, target)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        if proj:
            set_project(proj)  # persist the active project only after the switch succeeds
        print(f"Switched to: {path}")

    elif cmd == "merge":
        if len(sys.argv) < 4:
            print("Error: merge requires source and target session identifiers")
            print("Usage: sessions.py merge <source> <target> [--keep]")
            sys.exit(1)
        keep = "--keep" in sys.argv[4:]
        # Source and target each take an independent optional '<proj>/' prefix, so turns
        # written into the wrong project can be moved into the right one. Each side falls
        # back to the ambient project when unprefixed. The active project follows the target.
        proj_s, source = split_project(sys.argv[2])
        proj_t, target = split_project(sys.argv[3])
        source_dir = (get_sessions_root() / proj_s) if proj_s else sessions_dir
        target_dir = (get_sessions_root() / proj_t) if proj_t else sessions_dir
        try:
            src_path, tgt_path = merge_sessions(source_dir, source, target_dir, target, keep_source=keep)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        if proj_t:
            set_project(proj_t)  # persist the target's project as active, only after success
        action = "kept" if keep else "deleted"
        print(f"Merged {src_path} → {tgt_path} (source {action})")
        print(f"Switched to: {tgt_path}")

    elif cmd == "end":
        session = get_current_session(sessions_dir)
        if not session:
            print("No active session to end.")
            sys.exit(1)
        end_session(session, sessions_dir)
        print(f"Ended: {session}")

    elif cmd == "detect-project":
        config = load_config()
        project = get_project_name(config)
        sessions_root = Path(config.get("sessions_root", "~/sessions")).expanduser()
        print(f"Project: {project}")
        print(f"Sessions dir: {sessions_root / project}")

    elif cmd == "sessions-dir":
        print(sessions_dir)

    elif cmd == "pending-path":
        print(sessions_dir / _pending_filename())

    elif cmd == "stop-hook":
        run_stop_hook()

    elif cmd == "read-transcript":
        if len(sys.argv) < 3:
            session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
            if not session_id:
                print("Error: read-transcript requires a session-id argument or CLAUDE_CODE_SESSION_ID env var")
                sys.exit(1)
        else:
            session_id = sys.argv[2]
        result = read_transcript(session_id)
        print(json.dumps(result, indent=2))

    elif cmd == "capture-path":
        if len(sys.argv) < 4:
            print("Error: capture-path requires project and name")
            sys.exit(1)
        path = capture_path(sys.argv[2], sys.argv[3])
        print(path)

    elif cmd == "list-projects":
        projects = list_projects()
        if not projects:
            print("No projects found.")
        else:
            for proj in projects:
                print(proj)

    elif cmd == "summarize":
        # Optional '<proj>/<spec>' prefix (read-only view; does not change active project).
        if len(sys.argv) > 2:
            proj, spec = split_project(sys.argv[2])
            spec = spec or None
        else:
            proj, spec = None, None
        op_dir = project_sessions_dir(proj) if proj else sessions_dir
        print(summarize_session(op_dir, spec))

    elif cmd == "decisions":
        # Optional '<proj>/<spec>' prefix (read-only view). Spec takes summarize's forms; default is all turns.
        if len(sys.argv) > 2:
            proj, spec = split_project(sys.argv[2])
            spec = spec or None
        else:
            proj, spec = None, None
        op_dir = project_sessions_dir(proj) if proj else sessions_dir
        print(decisions_markdown(op_dir, spec))

    elif cmd == "capture":
        if len(sys.argv) < 5:
            print("Error: capture requires project, name, and overview")
            print("Usage: capture <proj> <name> <overview>")
            sys.exit(1)
        project = sys.argv[2]
        name = sys.argv[3]
        overview = " ".join(sys.argv[4:])
        if not overview.strip():
            print("Error: overview cannot be empty", file=sys.stderr)
            sys.exit(1)
        path = capture_session(project, name, overview.strip())
        print(f"Captured: {path}")

    elif cmd == "activate-capture":
        if len(sys.argv) < 4:
            print("Error: activate-capture requires project and session file path")
            print("Usage: activate-capture <proj> <path>")
            sys.exit(1)
        proj = sys.argv[2]
        path = Path(sys.argv[3]).expanduser()
        if not path.exists():
            print(f"Error: captured session file not found: {path}", file=sys.stderr)
            sys.exit(1)
        activate_session(proj=proj, session_path=path)
        print(f"Active session: {path}")

    elif cmd in ("set-sessions-dir", "set-project"):
        if len(sys.argv) < 3:
            print(f"Error: {cmd} requires a directory name")
            sys.exit(1)
        project_dir = set_project(sys.argv[2])
        print(f"Project dir: {project_dir}")

    else:
        print(f"Unknown command: {cmd}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
