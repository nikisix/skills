"""Copy the worklog's own tasks for today and the previous working day to a Slack conversation.

Days: today (when `worklog.org` has an entry for it) and the latest earlier Mon-Fri day that has an
entry. Weekends, gaps, empty day headers, and days dated after today are skipped. A day counts as
having an entry when anything is left after the auto-generated lines are removed.

Removed: every headline tagged `:auto:` with its subtree (the `** Slack :chat:auto:` group, action
items, dated follow-ups) and every `meetings (auto)` marker subheading. Everything else under the day
is copied: headlines with their keyword, body text, and deadlines. Property and logbook drawers and
`CLOSED:` stamps are dropped.

Runs once per local day (`state.last_worklog_post`) so the 06:30/07:30/08:30 retries do not repeat
it; `--force` overrides. Run it before the digests land so the copy holds only what was hand-written.

Target: `worklog_channel: <conversation id>` in meetings/slack.yaml (the id in the Slack URL, e.g.
D0B3H2HBY77 for a DM with yourself). fetch_slack.py never reads that conversation back.
Token: the same user token as fetch_slack.py; posting needs the `chat:write` user scope on top of the
read scopes.

Usage: post_worklog.py [--dry-run] [--force] [--today YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import date, timedelta

from config import Paths, add_org_dir_arg, parse_args_or_none, paths_from_args
from fetch_slack import SlackClient, SlackConfig, token
from orgfile import DAY_RE, INLINE_LINK_RE, OrgDoc, headline_parts
from state import State

EXIT_NOTHING = 2
CHUNK = 3500  # Slack shows ~4000 characters of one message before "see more"
STATE_EMOJI = {"TODO": "⬜", "INPROGRESS": "🔄", "DONE": "✅", "BLOCKED": "⛔"}
BULLETS = ["•", "◦", "▪"]
_PLANNING = re.compile(r"\b(DEADLINE|SCHEDULED):\s*<(\d{4}-\d{2}-\d{2}) [A-Za-z]{3}[^>]*>")
_LIST_MARK = re.compile(r"^(?:[-+]|\d+[.)])\s+")
_CODE = re.compile(r"(?<![\w=~])[=~]([^=~\s][^=~]*?)[=~](?![\w=~])")


@dataclass
class Item:
    depth: int
    text: str
    head: bool  # a headline (vs a body line)


def is_auto(parts) -> bool:
    """`parts` is headline_parts(): an auto-generated headline or a `meetings (auto)` marker."""
    _, _, title, tags = parts
    return "auto" in tags or title.startswith("meetings (auto)")


def mrkdwn(text: str) -> str:
    """Org inline text -> Slack mrkdwn: links become <url|label>, & < > are escaped, =code= becomes `code`."""
    out, pos = [], 0
    for m in INLINE_LINK_RE.finditer(text):
        out.append(_esc(text[pos:m.start()]))
        target, label = m.group(1), m.group(2)
        if re.match(r"https?://", target):
            out.append(f"<{target}|{_esc(label)}>" if label else f"<{target}>")
        else:  # file:/id: links mean nothing in Slack
            out.append(_esc(label or target))
        pos = m.end()
    out.append(_esc(text[pos:]))
    return _CODE.sub(r"`\1`", "".join(out))


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def day_items(lines: list[str]) -> list[Item]:
    """Hand-written content of one day's section (the lines under its `* <date>` header)."""
    items: list[Item] = []
    skip_level = 0  # inside the subtree of an auto headline of this level
    drawer = False
    depth = 0
    first_indent: int | None = None
    for line in lines:
        m = re.match(r"^(\*+) ", line)
        if m:
            level = len(m.group(1))
            if skip_level and level <= skip_level:
                skip_level = 0
            if skip_level:
                continue
            parts = headline_parts(line)
            if parts is None:
                continue
            if is_auto(parts):
                skip_level = level
                continue
            _, kw, title, _tags = parts
            depth, first_indent, drawer = max(0, level - 2), None, False
            items.append(Item(depth, f"{STATE_EMOJI[kw] + ' ' if kw in STATE_EMOJI else ''}{mrkdwn(title)}", True))
            continue
        if skip_level:
            continue
        s = line.strip()
        if drawer:
            drawer = s != ":END:"
            continue
        if s in (":PROPERTIES:", ":LOGBOOK:"):
            drawer = True
            continue
        if not s or s.startswith("CLOSED:") and not _PLANNING.search(s):
            continue
        if pm := _PLANNING.findall(s):
            if items:
                due = ", ".join(f"{k.lower()} {date.fromisoformat(d).strftime('%a %b')} {date.fromisoformat(d).day}" for k, d in pm)
                items[-1].text += f" _({due})_"
            continue
        indent = len(line) - len(line.lstrip())
        if first_indent is None:
            first_indent = indent
        extra = max(0, (indent - first_indent) // 2)
        items.append(Item(depth + 1 + extra, mrkdwn(_LIST_MARK.sub("", s)), False))
    return items


def render(items: list[Item]) -> list[str]:
    """One string per top-level headline (the unit chunks are cut on), each a block of bullet lines."""
    blocks: list[list[str]] = []
    for it in items:
        bullet = BULLETS[min(it.depth, len(BULLETS) - 1)]
        line = f"{'    ' * it.depth}{bullet} {it.text}"
        if it.head and it.depth == 0 or not blocks:
            blocks.append([])
        blocks[-1].append(line)
    return ["\n".join(b) for b in blocks]


def day_title(d: date, suffix: str) -> str:
    base = f"{d.strftime('%a %b')} {d.day}"
    return f"*Worklog · {base}{' · ' + suffix.strip() if suffix.strip() else ''}*"


def messages_for(title: str, blocks: list[str]) -> list[str]:
    """Pack blocks into messages of at most CHUNK characters; later messages get a "(cont.)" title."""
    cont = title.rstrip("*") + " (cont.)*"
    pieces: list[str] = []
    for b in blocks:
        while len(b) > CHUNK:  # one huge task: cut on a line boundary
            cut = b.rfind("\n", 0, CHUNK)
            cut = cut if cut > 0 else CHUNK
            pieces.append(b[:cut])
            b = b[cut:].lstrip("\n")
        pieces.append(b)
    msgs: list[str] = []
    head, cur = title, []
    for p in pieces:
        if cur and len(head) + sum(len(c) + 1 for c in cur) + len(p) + 1 > CHUNK:
            msgs.append("\n".join([head, *cur]))
            head, cur = cont, []
        cur.append(p)
    msgs.append("\n".join([head, *cur]))
    return msgs


def load_days(paths: Paths, today: date) -> dict[date, tuple[str, list[Item]]]:
    """date -> (header suffix, hand-written items) from worklog.org plus the archive months that can
    hold the previous working day. Future days are left out."""
    files = [paths.worklog]
    first = today.replace(day=1)
    for d in (today, first - timedelta(days=1)):
        a = paths.archive_for(d)
        if a not in files:
            files.append(a)
    out: dict[date, tuple[str, list[Item]]] = {}
    for f in files:
        if not f.exists():
            continue
        doc = OrgDoc.load(f)
        for idx, d in doc.day_headers():
            if d > today or d in out:
                continue
            items = day_items(doc.lines[idx + 1:doc.section_end(idx)])
            if items:
                out[d] = (DAY_RE.match(doc.lines[idx]).group(2), items)
    return out


def select_days(days: dict[date, tuple[str, list[Item]]], today: date) -> list[date]:
    """Previous working day with an entry, then today when it has one (oldest first)."""
    prev = next((d for d in sorted(days, reverse=True) if d < today and d.weekday() < 5), None)
    return [d for d in (prev, today) if d is not None and d in days]


def build(paths: Paths, today: date) -> list[str]:
    days = load_days(paths, today)
    out: list[str] = []
    for d in select_days(days, today):
        suffix, items = days[d]
        out.extend(messages_for(day_title(d, suffix), render(items)))
    return out


def run(paths: Paths, state: State, cfg: SlackConfig, client, today: date, dry_run: bool = False, force: bool = False) -> int:
    if not cfg.worklog_channel:
        print("no worklog_channel in meetings/slack.yaml; skipping the worklog post", file=sys.stderr)
        return EXIT_NOTHING
    if state.last_worklog_post == today.isoformat() and not force:
        print(f"already posted for {today}", file=sys.stderr)
        return EXIT_NOTHING
    msgs = build(paths, today)
    if not msgs:
        print("no worklog entries to post", file=sys.stderr)
        return EXIT_NOTHING
    for m in msgs:
        if dry_run:
            print(f"--- would post to {cfg.worklog_channel} ({len(m)} chars)\n{m}")
        else:
            client.post(cfg.worklog_channel, m)
    if not dry_run:
        state.last_worklog_post = today.isoformat()
        state.save()
        print(f"posted {len(msgs)} message(s) to {cfg.worklog_channel}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="post even if already posted today")
    ap.add_argument("--today", type=date.fromisoformat, default=None)
    add_org_dir_arg(ap)
    args = parse_args_or_none(ap, argv)
    if args is None:
        return 1
    paths = paths_from_args(args)
    cfg = SlackConfig.load(paths.slack_file)
    if cfg is None:
        print(f"no {paths.slack_file}; skipping the worklog post", file=sys.stderr)
        return EXIT_NOTHING
    tok = token()
    if not tok and not args.dry_run:
        print("no Slack token ($SLACK_USER_TOKEN or keychain item meetings-slack)", file=sys.stderr)
        return 1
    state = State.load(paths.state_file)
    try:
        client = SlackClient(tok) if tok and not args.dry_run else None
        return run(paths, state, cfg, client, args.today or date.today(), dry_run=args.dry_run, force=args.force)
    except Exception as exc:  # SlackApiError: missing_scope means the token lacks chat:write
        print(f"worklog post failed: {exc}", file=sys.stderr)
        if "missing_scope" in str(exc):
            print("add the chat:write user scope to the Slack app, reinstall, and update the keychain token", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
