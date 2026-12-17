import json
from datetime import date, datetime
from pathlib import Path

import render
from orgfile import Heading, OrgDoc
from people import People

FIX = Path(__file__).parent / "fixtures"


def people(org_dir):
    return People.load(org_dir / "meetings" / "people.yaml")


def day_headings(d):
    doc = OrgDoc.load(FIX / "worklog-sample.org")
    return doc.headings(doc.find_day(d), level=2)


def test_match_exact_title(org_dir):
    hs = day_headings(date(2026, 10, 20))
    h = render.match_heading("Rob 1:1", ["Nick", "Rob"], hs, people(org_dir))
    assert h is not None and h.title == "Rob 1-1"


def test_match_by_attendee_alias(org_dir):
    # digest title shares no word with "Reeder MR"; attendee David resolves via alias "reeder"
    hs = day_headings(date(2026, 10, 21))
    h = render.match_heading("Weekly catch-up", ["Nick", "David"], hs, people(org_dir))
    assert h is not None and h.title == "Reeder MR"


def test_match_excludes_auto_headings(org_dir):
    hs = [Heading(5, 2, None, "Rob 1-1", ["meeting", "auto"], None, None)]
    assert render.match_heading("Rob 1-1", ["Rob"], hs, people(org_dir)) is None


def test_no_match_below_threshold(org_dir):
    hs = day_headings(date(2026, 10, 21))
    assert render.match_heading("Platform Weekly Sync", ["Nick", "Lars"], hs, people(org_dir)) is None


def test_block_new_heading_shape(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True)
    assert lines[0] == "** Rob 1:1 :meeting:auto:"
    assert lines[1] == "*** meetings (auto) 2026-10-22T06:31 · source: slack · attendees: Nick, Rob"
    assert lines[2].startswith("   - Status on accuracy work")
    assert "   - Decided (committed): Align Jira buckets with David this week — Nick" in lines
    assert "   - Open: Who owns the accuracy dashboard?" in lines


def test_block_merged_has_no_heading_line(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=False)
    assert lines[0].startswith("*** meetings (auto)")
    assert not any(l.startswith("** ") for l in lines)


def test_body_bullets_sit_under_the_marker_subheading(org_dir):
    """The marker is a *** headline of its own so the summary and decisions are not body text of the
    ** heading (or of a hand-written heading on merge); action items follow as sibling *** lines."""
    d = json.loads((FIX / "digest-good.json").read_text())
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True)
    marker = lines.index("*** meetings (auto) 2026-10-22T06:31 · source: slack · attendees: Nick, Rob")
    first_item = next(i for i, l in enumerate(lines) if l.startswith("*** ") and i > marker)
    assert marker == 1
    assert all(l.startswith("   - ") for l in lines[marker + 1 : first_item]) and first_item > marker + 1


def test_mine_vs_others_keyword(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True)
    assert "*** send the sample CSV file - @Rob :waiting_on:auto:" in lines
    assert "*** TODO build a proof-diff tool for CSV exports - @Nick :commitment:auto:" in lines
    # dated follow-up is NOT in the block; undated one is, with a TBD bullet
    assert not any("sync with Rob on the roadmap" in l for l in lines)
    i = lines.index("*** TODO revisit accuracy targets - @Nick :follow_up:auto:")
    assert lines[i + 1] == "    - when: TBD"


def test_jira_link_placement(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True)
    i = lines.index(
        "*** TODO draft the CSV proofs runbook - @Nick - [[https://rmt.atlassian.net/browse/DEV-10173][DEV-10173]] :commitment:auto:"
    )
    assert lines[i + 1] == "    DEADLINE: <2026-10-23 Fri>"


def test_unresolved_owner(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    d["action_items"] = [
        {"text": "ping legal", "owner": "Mitch Slavens", "due": None, "jira": None, "ticket_worthy": False},
        {"text": "find an owner", "owner": None, "due": None, "jira": None, "ticket_worthy": False},
    ]
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True)
    assert "*** ping legal - @Mitch Slavens :waiting_on:auto:" in lines  # named but off-roster: keep the name
    assert "*** find an owner - @? :waiting_on:auto:" in lines  # nobody named: a finding


def test_followup_item_shape(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    lines = render.followup_item(d["follow_ups"][0], d, people(org_dir))
    assert lines == [
        "** TODO sync with Rob on the roadmap - @Nick :follow_up:auto:",
        "   SCHEDULED: <2026-10-28 Wed>",
        "   - from: [[file:worklog.org::*Rob 1:1][2026-10-20 Rob 1:1]]",
    ]


def test_org_date():
    assert render.org_date(date(2026, 10, 28)) == "<2026-10-28 Wed>"


def real_headings():
    doc = OrgDoc.load(FIX / "real-headings.org")
    return doc.headings(doc.find_day(date(2026, 10, 21)), level=2)


def test_no_match_on_url_tokens(org_dir):
    # "dev" must not match the Jira URL tokens of a linked heading
    assert render.match_heading("Dev standup", ["Nick"], real_headings(), people(org_dir)) is None


def test_no_match_on_single_generic_word(org_dir):
    assert render.match_heading("MR review", ["Nick", "Lars"], real_headings(), people(org_dir)) is None


def test_match_two_title_tokens(org_dir):
    h = render.match_heading("RFP generation sync", ["Nick"], real_headings(), people(org_dir))
    assert h is not None and h.title == "meet with Johnathan about RFP generation"


def test_real_heading_shapes(org_dir):
    hs, p = real_headings(), people(org_dir)
    assert render.match_heading("Rob 1:1", ["Nick", "Rob"], hs, p).title == "Rob 1-1"
    assert render.match_heading("Abhi MR walkthrough", ["Nick", "Abhi"], hs, p).title == "Abhi's MR"
    for title, who in [("Ontology 2.0 planning", ["Nick"]), ("Weekly catch-up", ["Nick", "Lars"]),
                       ("Design review", ["Nick"]), ("Skill planning", ["Nick"])]:
        assert render.match_heading(title, who, hs, p) is None, title


def test_tokens_drop_single_chars():
    assert "j" not in render.tokens("J.T. can't make it") and "jt" not in render.tokens("J.T.")


def test_render_sanitizes_multiline_strings(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    d["title"] = "Bad\ntitle"
    d["summary"] = "Line one.\n* TODO injected top-level\n- bullet"
    d["action_items"][0]["text"] = "* do\nthe thing"
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True)
    assert lines[0] == "** Bad title :meeting:auto:"
    assert "   - Line one. * TODO injected top-level - bullet" in lines
    assert any(l.startswith("*** TODO do the thing - @Nick") for l in lines)
    assert not any(l.startswith("* ") or l == "- bullet" for l in lines)


def test_chat_block_tag(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    d["kind"], d["title"] = "chat", "Slack #tron"
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True)
    assert lines[0] == "** Slack #tron :chat:auto:"


def test_chat_block_renders_one_level_deeper(org_dir):
    """Chat blocks nest under a per-day `** Slack` group: heading ***, marker and items ****."""
    d = json.loads((FIX / "digest-good.json").read_text())
    d["kind"] = "chat"
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True, level=3)
    assert lines[0] == "*** Rob 1:1 :chat:auto:"
    assert lines[1].startswith("**** meetings (auto) 2026-10-22T06:31")
    assert all(l.startswith(("**** ", "   - ", "    ")) for l in lines[2:])  # 4-space: DEADLINE / "- when: TBD"
    assert any(l.startswith("**** TODO ") for l in lines)


def test_item_line_carries_category_tag(org_dir):
    item = {"text": "Ship it", "owner": "Nick", "due": None, "jira": "DEV-1", "ticket_worthy": False,
            "category": "commitment", "effort": "S"}
    assert render._item_lines(item, people(org_dir))[0] == (
        "*** TODO Ship it - @Nick - [[https://rmt.atlassian.net/browse/DEV-1][DEV-1]] :commitment:auto:")
    assert render.item_headline(item, people(org_dir)) == "Ship it - @Nick - [[https://rmt.atlassian.net/browse/DEV-1][DEV-1]]"
    other = {"text": "Send it", "owner": "Rob", "due": None, "jira": None, "ticket_worthy": False}  # legacy: no category
    assert render._item_lines(other, people(org_dir))[0] == "*** Send it - @Rob :waiting_on:auto:"


def test_followup_lines_carry_follow_up_tag(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    fu = {"text": "Sync w/ Rob", "with": ["Rob"], "when": "2026-10-24", "category": "follow_up", "effort": None}
    assert render.followup_item(fu, d, people(org_dir))[0] == "** TODO Sync w/ Rob - @Nick :follow_up:auto:"
    assert render.followup_headline(fu, people(org_dir)) == "Sync w/ Rob - @Nick"
    fu["category"] = "decision"
    assert render.followup_item(fu, d, people(org_dir))[0].endswith(":decision:auto:")
    undated = {"text": "revisit targets", "with": ["Rob"], "when": None, "category": "follow_up", "effort": None}
    d["follow_ups"], d["action_items"] = [undated], []
    assert render.meeting_children(d, people(org_dir))[0] == "*** TODO revisit targets - @Nick :follow_up:auto:"


def test_chat_block_is_compact(org_dir):
    """A chat block keeps the summary bullet, my TODOs, and follow-ups; decisions, open questions, and
    other people's items are left to the ledger (their rows still land, see write_org)."""
    d = {**json.loads((FIX / "digest-good.json").read_text()), "kind": "chat"}
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True, level=3)
    marker = next(i for i, l in enumerate(lines) if l.startswith("**** meetings (auto)"))
    assert lines[0].endswith(":chat:auto:")
    assert lines[marker + 1].startswith("   - ") and not lines[marker + 2].startswith("   - ")
    assert not any("Decided" in l or "Open:" in l for l in lines)
    assert not any(":waiting_on:" in l for l in lines)
    assert "**** TODO build a proof-diff tool for CSV exports - @Nick :commitment:auto:" in lines
    assert "**** TODO revisit accuracy targets - @Nick :follow_up:auto:" in lines


def test_meeting_block_keeps_everything(org_dir):
    d = json.loads((FIX / "digest-good.json").read_text())
    lines = render.meeting_block(d, people(org_dir), datetime(2026, 10, 22, 6, 31), new_heading=True)
    assert any("Decided" in l for l in lines) and any("Open:" in l for l in lines)
    assert any(":waiting_on:" in l for l in lines)
