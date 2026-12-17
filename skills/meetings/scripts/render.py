"""Render a digest into org lines, and match a digest against hand-written headings on its day."""

from __future__ import annotations

import re
from datetime import date, datetime

from config import JIRA_BROWSE
from orgfile import DOW, Heading, org_text
from people import People

STOPWORDS = {"meeting", "sync", "call", "with", "and", "the", "on", "re", "w", "a", "an", "of", "for"}
MATCH_THRESHOLD = 0.34
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[0-9]+)*")


def org_date(d: date) -> str:
    return f"<{d.isoformat()} {DOW[d.weekday()]}>"


def tokens(text: str) -> set[str]:
    """Lowercased word tokens; '-' survives only between digits ('1-1' stays one token)."""
    text = re.sub(r"(?<!\d)-|-(?!\d)", " ", text.lower())
    text = text.replace(":", "-") if re.search(r"\d:\d", text) else text
    return {t for t in _TOKEN_RE.findall(text) if t not in STOPWORDS and len(t) >= 2}


def attendee_tokens(attendees: list[str], people: People) -> set[str]:
    """Alias tokens of every attendee except me (person-name evidence for matching)."""
    out: set[str] = set()
    for name in attendees:
        canonical = people.resolve(name)
        if canonical and not people.is_me(canonical):
            out |= people.tokens_for(canonical)
        elif not canonical:
            out |= tokens(name)
    return {t for t in out if len(t) >= 2}


def digest_tokens(title: str, attendees: list[str], people: People) -> set[str]:
    return tokens(title) | attendee_tokens(attendees, people)


def score_heading(digest_toks: set[str], heading_toks: set[str]) -> float:
    """Overlap coefficient |A∩B| / min(|A|,|B|): one strong shared token (an attendee alias)
    is enough to match a short hand-written heading; disjoint sets score 0."""
    if len(digest_toks) < 1 or len(heading_toks) < 1:
        return 0.0

    intersection = len(digest_toks.intersection(heading_toks))
    # union = len(digest_toks.union(heading_toks))
    return intersection/min([len(heading_toks), len(digest_toks)])


def match_heading(title: str, attendees: list[str], headings: list[Heading], people: People) -> Heading | None:
    """Best non-auto heading on the day. A single shared token is evidence only when it names an
    attendee; otherwise at least two title words must be shared. Merging under the wrong hand-written
    heading is the worst silent failure, so the bar errs toward 'no match' (a new :auto: heading)."""
    tt, at = tokens(title), attendee_tokens(attendees, people)
    dt = tt | at
    best, best_score = None, 0.0
    for h in headings:
        if "auto" in h.tags:
            continue
        ht = tokens(h.title)
        if h.owner:
            ht |= tokens(h.owner)
        shared = dt & ht
        if not (shared & at) and len(shared & tt) < 2:
            continue
        s = score_heading(dt, ht)
        if s > best_score:
            best, best_score = h, s
    return best if best_score >= MATCH_THRESHOLD else None


# --- rendering -----------------------------------------------------------


def _owner_suffix(owner: str | None, people: People) -> str:
    """@Roster name; an off-roster but named owner keeps the name as given; nobody named -> @?."""
    canonical = people.resolve(owner) if owner else None
    return f" - @{org_text(canonical or owner) or '?'}"


def _jira_suffix(key: str | None) -> str:
    return f" - [[{JIRA_BROWSE}{key}][{key}]]" if key else ""


def item_category(item: dict, people: People) -> str:
    """The item's category tag; a legacy item without one splits by owner (mine -> commitment)."""
    return item.get("category") or ("commitment" if people.is_me(item.get("owner")) else "waiting_on")


def item_headline(item: dict, people: People) -> str:
    """Headline text without keyword or tags: the form a `::*` link resolves against (the locator)."""
    return f"{org_text(item['text'])}{_owner_suffix(item.get('owner'), people)}{_jira_suffix(item.get('jira'))}"


def followup_headline(fu: dict, people: People) -> str:
    return f"{org_text(fu['text'])} - @{people.me}"


def _item_lines(item: dict, people: People, level: int = 2) -> list[str]:
    mine = people.is_me(item.get("owner"))
    keyword = "TODO " if mine else ""
    stars = "*" * (level + 1)
    head = f"{stars} {keyword}{item_headline(item, people)} :{item_category(item, people)}:auto:"
    lines = [head]
    if item.get("due"):
        lines.append(f"    DEADLINE: {org_date(date.fromisoformat(item['due']))}")
    return lines


def _chat_keeps(item: dict, people: People) -> bool:
    """A chat block shows only my TODOs and follow-ups."""
    return people.is_me(item.get("owner")) or item_category(item, people) == "follow_up"


def meeting_body(d: dict, people: People, now: datetime, level: int = 2) -> list[str]:
    """The marker as its own subheading one level below the block heading (`level`), with summary,
    decisions, and open questions as its bullets (a chat keeps only the summary), so they never become body text of the heading
    (or of a hand-written heading on merge)."""
    lines: list[str] = []
    attendees = ", ".join(d.get("attendees") or [])
    stars = "*" * (level + 1)
    lines.append(f"{stars} meetings (auto) {now.strftime('%Y-%m-%dT%H:%M')} · source: {d['source']} · attendees: {attendees}")
    lines.append(f"   - {org_text(d['summary'])}")
    if d.get("kind") == "chat":
        return lines  # chat stays compact: the summary only; decisions and open questions live in the ledger
    for dec in d.get("decisions") or []:
        by = f" — {org_text(people.resolve(dec.get('by')) or dec.get('by'))}" if dec.get("by") else ""
        lines.append(f"   - Decided ({dec['firmness']}): {org_text(dec['text'])}{by}")
    for q in d.get("open_questions") or []:
        lines.append(f"   - Open: {org_text(q.get('text') if isinstance(q, dict) else q)}")
    return lines


def meeting_children(d: dict, people: People, level: int = 2) -> list[str]:
    """The child items one level below the block heading: action items and undated follow-ups."""
    lines: list[str] = []
    stars = "*" * (level + 1)
    for item in d.get("action_items") or []:
        if d.get("kind") == "chat" and not _chat_keeps(item, people):
            continue  # someone else's item from chat: ledger row only, no worklog headline
        lines.extend(_item_lines(item, people, level))
    for fu in d.get("follow_ups") or []:
        if fu.get("when"):
            continue  # dated follow-ups live under their target day (write_org)
        lines.append(f"{stars} TODO {followup_headline(fu, people)} :{fu.get('category') or 'follow_up'}:auto:")
        lines.append("    - when: TBD")
    return lines


def meeting_block(d: dict, people: People, now: datetime, new_heading: bool, level: int = 2) -> list[str]:
    """`level` is the block heading's depth: 2 for a meeting under the day, 3 for a chat inside the
    day's `** Slack` group."""
    tag = "chat" if d.get("kind") == "chat" else "meeting"
    head = [f"{'*' * level} {org_text(d['title'])} :{tag}:auto:"] if new_heading else []
    return head + meeting_body(d, people, now, level) + meeting_children(d, people, level)


def followup_item(fu: dict, d: dict, people: People, link_file: str = "worklog.org") -> list[str]:
    """`d['title']` should be the heading the meeting actually landed under, so the backlink resolves."""
    when = date.fromisoformat(fu["when"])
    return [
        f"** TODO {followup_headline(fu, people)} :{fu.get('category') or 'follow_up'}:auto:",
        f"   SCHEDULED: {org_date(when)}",
        f"   - from: [[file:{link_file}::*{org_text(d['title'])}][{d['date']} {org_text(d['title'])}]]",
    ]
