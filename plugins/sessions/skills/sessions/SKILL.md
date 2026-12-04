---
name: sessions
description: >
  Direct session management. Invoke on /sessions followed by a command, or when user says start/end/switch/scan/resume/current a session. Maps cleanly to Python script calls with minimal reasoning.
user-invocable: true
subagent: true
model: haiku
---

# Sessions

Maintains a central per-project session log — prompts, decisions, file changes, and
blockers — so the work we do together is never lost between conversations. Sessions
are stored in a configurable central directory (default `~/sessions/<project>/`),
shared across all git worktrees for the same repo.

The helper script lives at:
```
<skill-dir>/scripts/sessions.py
```

Config file (create if absent):
```
<skill-dir>/config.yaml
```

---

## Direct Command Mapping

Each invocation maps directly to a single Python call. No decision trees—just execute:

**Active-project visibility.** Every user-facing command prints the resolved active
project to **stderr** before running (e.g. `[sessions] active project: skills → …`).
It never touches stdout, so machine-readable output stays clean. Relay it to the user
so they always know which project is being written to. Note the announce reflects the
*ambient* project as it was before the command ran — for a prefixed write like
`resume <proj>/<n>`, also relay the command's `Resumed:`/`Switched to:` path, which is
what confirms the actual target.

**Project routing (optional `<proj>/` prefix).** `scan`, `switch`, `resume`, `merge`,
and `summarize` accept an optional project, parsed the same way as `init <proj>/<session>`:

| Command | With project |
|---------|--------------|
| `scan` / `list-sessions` | `scan <proj>` — view a project (read-only, active project unchanged) |
| `switch` | `switch <proj>/<n>` — switch within `<proj>` and **make it active** |
| `resume` | `resume <proj>/<n>` — resume within `<proj>` and **make it active** |
| `merge` | `merge <sproj>/<src> <tproj>/<tgt>` — cross-project; each `<proj>/` is independent and optional |
| `summarize` | `summarize <proj>/<spec>` — summarize a project's active session (read-only) |

Write commands (`switch`/`resume`/`merge`) persist the prefix as the active project.
Read commands (`scan`/`list-sessions`/`summarize`) only view it. `merge` is the one
command taking two prefixes — source and target are independent, so
`merge <sproj>/<src> <tproj>/<tgt>` moves turns across projects (the common fix for
turns logged into the wrong project). Each side falls back to the active project when
unprefixed, and the active project follows the target after a successful merge.

### /sessions set-sessions-dir \<dir\>  (alias: /sessions set-project \<dir\>)

```bash
python3 <skill-dir>/scripts/sessions.py set-sessions-dir <dir>
```

Create `<dir>` inside `$sessions_root` and make it the active project folder for this
Claude session. Subsequent bare `init <name>` calls will use this folder. Print the
created directory path.

### /sessions init \<name\>

Three equivalent forms — all create a numbered session file and set it as current:

```bash
# Use auto-detected (or set-sessions-dir) project folder
python3 <skill-dir>/scripts/sessions.py init <name>

# Explicit folder + name (two args)
python3 <skill-dir>/scripts/sessions.py init <dir> <name>

# Slash notation (single arg with /)
python3 <skill-dir>/scripts/sessions.py init <dir>/<name>
```

When `<dir>` is provided, it is created if absent and set as the active project for
this session. Print the created file path. If user asks to scan prior sessions first,
run `/sessions scan` separately.

### /sessions scan  (alias: /sessions list-sessions \<proj\>)

```bash
# Active project
python3 <skill-dir>/scripts/sessions.py scan

# A specific project (read-only; does not change the active project)
python3 <skill-dir>/scripts/sessions.py scan <proj>
python3 <skill-dir>/scripts/sessions.py list-sessions <proj>
```

Print all session filenames and overviews. `list-sessions <proj>` is an alias for
`scan <proj>`.

### /sessions current

```bash
python3 <skill-dir>/scripts/sessions.py current
```

Print active session file path and overview.

### /sessions end

```bash
python3 <skill-dir>/scripts/sessions.py flush
python3 <skill-dir>/scripts/sessions.py end
```

Flush pending turn, then end the session. Confirm the path.

### /sessions switch \<n\>

```bash
python3 <skill-dir>/scripts/sessions.py flush
python3 <skill-dir>/scripts/sessions.py switch <n>
```

Where `<n>` is session number or slug fragment. Flush first, then switch. Use
`switch <proj>/<n>` to switch into another project and make it the active project.

### /sessions resume \<n\>

```bash
python3 <skill-dir>/scripts/sessions.py flush
python3 <skill-dir>/scripts/sessions.py resume <n>
```

Where `<n>` is session number or slug fragment. Flush first, then resume. Use
`resume <proj>/<n>` to resume a session in another project and make it the active project.

### /sessions detect-project

```bash
python3 <skill-dir>/scripts/sessions.py detect-project
```

Print auto-detected project name and sessions directory.

### /sessions summarize [spec]

```bash
python3 <skill-dir>/scripts/sessions.py summarize [spec]

# Summarize another project's active session (read-only; active project unchanged)
python3 <skill-dir>/scripts/sessions.py summarize <proj>/[spec]
```

Emit session data scoped to `spec`, then **synthesize a git-commit-style summary** from the output.
With a `<proj>/` prefix, it reads that project's *current* session — if the project has no
active session, the script prints a clear error (switch/resume into one first).

**Argument forms:**

| Spec | Behavior |
|------|----------|
| *(none)* | Print the `## Overview` section verbatim — no synthesis needed |
| `a-b` | Emit turns a through b (inclusive) |
| `a-` | Emit turns a through the last turn |
| `-n` | Emit the last n turns |
| `YYYY-MM-DD` | Emit all turns since that date (inclusive) |
| `groups` | Emit the H1 turn-group outline as JSON: `{"session", "groups": [{"title", "summary", "turns", "range"}]}`; print it as a nested outline |

**No-arg:** the script prints the Overview text. Print it directly to the user.

**With spec:** the script prints a JSON object:
```json
{
  "session": "<slug>",
  "range_desc": "<human-readable range>",
  "turns": [
    {"num": 1, "timestamp": "YYYY-MM-DD HH:MM", "block": "<raw turn markdown>"}
  ]
}
```

Read the `block` field of each turn to extract `### Summary`, `### Files Changed`,
`### Decisions`, and `### Errors/Blockers`. Then write a git-commit-style message:

- **Subject line** (imperative, ≤72 chars): a synthesized phrase describing what changed
  across all selected turns. Example: `Add summarize command to sessions skill`
- **Blank line**
- **Body**: bullet points grouped by theme (not per-turn). Prefer 3–7 bullets.
- **Files changed** footer if any files appear across the turns.
- **Decisions** footer if notable decisions appear.

Print the full commit message to the user. Do not add any framing text around it.

---

## Turn-End Logging (Every Turn)

**After every response**, write the pending turn JSON as your final action before
finishing. The Stop hook reads this file and appends the formatted turn to the
session note.

Get the correct path first:

```bash
python3 <skill-dir>/scripts/sessions.py pending-path
```

Write the JSON to that path. The filename includes the current `CLAUDE_CODE_SESSION_ID` (e.g.
`.pending-turn-8670aafb-….json`), so parallel sessions each write to their own file without
clobbering each other. The Stop hook reads the same session-scoped file, so the turn always
lands in the right session note.

Structure:

```json
{
  "prompt": "<verbatim user prompt>",
  "summary": "<1–2 sentences: what you did and why>",
  "files_changed": [
    {"path": "relative/path/to/file.py", "action": "created|edited|deleted"}
  ],
  "decisions": [
    {
      "question": "<the question as posed, verbatim where it was asked>",
      "answered_by": "human|agent",
      "choices": ["<option A>", "<option B>", "<option C>"],
      "selected": "<the chosen option, exactly as listed in choices>",
      "rationale": "<optional: why this choice>"
    }
  ],
  "errors_blockers": [
    "Error: could not find file X — resolved by creating it"
  ],
  "group": {"title": "<short H1 title for a new group of turns>", "summary": "<one line>"},
  "overview": "<updated one-paragraph summary of the entire session so far>"
}
```

- Omit empty arrays (`files_changed`, `decisions`, `errors_blockers`).
- **Decisions are structured records, so a human can review the decision without reading the code.**
  Record every question you posed (including AskUserQuestion) and every choice you made yourself:
  - `question`: the question as posed to the user, or as you framed it for yourself.
  - `answered_by`: `human` when a person answered it (including a selected option or a typed answer);
    `agent` when no person answered and you chose the option yourself.
  - `choices`: every option offered, in order. Leave it empty for a free-text answer.
  - `selected`: the chosen option, exactly as it appears in `choices`. For a multi-select question,
    pass a list. For a free-text answer, put the answer here.
  - `rationale`: optional, one sentence.
  - A plain string is still accepted for a one-line decision, but prefer the structured form.
  The renderer writes each choice as a checkbox, checks and bolds the selected one, and puts
  `answered_by` in parentheses after the question.
- The `overview` field replaces the `## Overview` section in the session file.
  Keep it to one paragraph; write it as if explaining the session to a future
  version of yourself who needs to decide whether this session is relevant.
- **Turn groups (`group`, optional).** A group is an H1 heading that summarizes one or more
  consecutive turns. Include `group` only on the turn that **starts a new topic** (the first
  turn of a session, a new task, a clear change of subject); omit it and the turn joins the
  current group. The script writes `---`, `# <title> (Turns a–b)` and the summary line before
  the turn, and keeps every group's `(Turns a–b)` range correct on append and merge. Write the
  title as an outcome ("Phase 6 built: broker, runner, monitor"), not an activity. Sessions
  that never open a group stay flat, exactly as before.
- The `summary` field is for this turn only; `overview` covers the whole
  session.
- For `/session-end` turns, include `"session_end": true` at the top level.

**Why this matters:** the Stop hook is the reliable write path. Even if
context is compacted or another skill triggers, the hook fires and processes
whatever is in the pending file. Never skip this write.

**If the session ID changes mid-conversation** (Claude Code can rotate `CLAUDE_CODE_SESSION_ID`),
the new ID has no `.current-session-<id>` pointer. The hook and `flush` then adopt the project's most
recently written pointer, copy it to the new ID, and warn. A turn is deleted only after it has been
appended: one that cannot be placed or fails to write is kept as `.orphan-turn-<id>-<ts>.json` and the
warning names it. Always call `pending-path` each turn rather than reusing an earlier path, since the
filename embeds the current ID.

---

## Session File Format

```markdown
# <Session Title>
<!-- Update H1 if the session focus shifts significantly -->

## Overview

One paragraph. Updated each turn via the `overview` field in the pending JSON.

---

*Started: YYYY-MM-DD HH:MM*

## Turn 1 — YYYY-MM-DD HH:MM

### Prompt

Verbatim user prompt.

### Summary

What you did and why — one or two sentences.

### Files Changed

| File | Action |
|------|--------|
| `path/to/file.py` | edited |

### Decisions

- Question: Which approach should the refactor take? (Human)
  - [ ] Rewrite the module
  - [x] **Wrap the existing module**
  - [ ] Leave it alone
  - Rationale: Smallest change that unblocks the parser work.
- Question: Should the cleanup pass also touch the tests? (Agent)
  - Answer: **No, out of scope**

### Errors/Blockers

- Build failed due to missing dep Z — resolved by installing it

---

*Ended: YYYY-MM-DD HH:MM*
```

**Formatting guidelines:**
- Target 120-column line width; exceed it only for tables or mermaid diagrams
  that can't be shortened without losing meaning
- Use mermaid diagrams to illustrate flows, architectures, or sequences
- Use tables for comparisons, option lists, file change logs
- Use markdown links when referencing files or prior sessions

---

### /sessions capture \<proj\> \<name\>

Captures the current Claude Code session as a session file. Steps:

**1. Read the transcript:**
```bash
python3 <skill-dir>/scripts/sessions.py read-transcript
```
(Uses `$CLAUDE_CODE_SESSION_ID` automatically. Output: JSON with `title`, `turns`, `files_changed`.)

**2. Get the target file path:**
```bash
python3 <skill-dir>/scripts/sessions.py capture-path <proj> <name>
```

**3. Synthesize and write the session file.**

Using the transcript JSON + your own conversation context, generate a full session markdown
file and write it to the path from step 2 using the Write tool. Use this format:

```markdown
# <Title from aiTitle or derived from name>

## Overview

<One paragraph summarizing the entire session — what was attempted, decided, and changed.>

---

*Captured: YYYY-MM-DD HH:MM*

## Turn 1 — <timestamp from first user message>

### Prompt
<verbatim or lightly cleaned user prompt>

### Summary
<1–2 sentences: what was done and why>

### Files Changed
| File | Action |
|------|--------|
| `path/to/file` | edited |

### Decisions
- Question: <question as posed> (Human | Agent)
  - [ ] <option not chosen>
  - [x] **<selected option>**
  - Rationale: <optional>
- <one entry per question or choice made in this turn>

---
...repeat for each real user↔assistant turn...
```

- Skip system-injected turns (command outputs, /model switches, interrupt notices).
- Group each real user prompt with the assistant work that followed it as one Turn.
- Files changed: include only turns where actual file edits happened.

**4. Make the captured session active.** After the Write succeeds, run the path from step 2
(`<proj>` is the same project as step 2):
```bash
python3 <skill-dir>/scripts/sessions.py activate-capture <proj> <path>
```
This sets the captured session as the current session for its project and makes `<proj>` the
active project, the same as `resume <proj>/<n>`. Capture is not complete until this step runs.

---

## Reviewing Prior Sessions

When user asks about previous work:

1. Run `/sessions scan` to list overviews
2. Identify relevant sessions by filename slug + overview text
3. Offer to read: *"Session N (`slug`) looks relevant — want me to read it in full?"*
4. Only read full file after explicit user confirmation

This avoids context pollution while keeping past work discoverable.
