from datetime import date

import pytest

import post_worklog
from config import Paths
from fetch_slack import SlackConfig, select_conversations
from state import State

WORKLOG = """\
* <2026-12-04 Fri> OOO-Afternoon
** INPROGRESS Multi-LOC MR review
** Slack :chat:auto:
*** Slack DM Abhi :chat:auto:
**** meetings (auto) 2026-12-07T05:36 · source: slack
   - chat summary
**** TODO auto item - @Nick :commitment:auto:
* <2026-12-05 Sat>
** TODO weekend thing
* <2026-12-07 Mon>
** DONE send projection
   CLOSED: [2026-12-07 Mon 10:00]
   - see [[https://rmt.atlassian.net/browse/DEV-1][DEV-1]] & =code= <x>
** TODO review MR
   DEADLINE: <2026-12-09 Wed>
   :PROPERTIES:
   :ID: abc
   :END:
   - top
     - nested
** Rob 1-1
*** meetings (auto) 2026-12-07T05:36 · source: teams
    - summary bullet
*** TODO follow up - @Nick :follow_up:auto:
* <2026-12-08 Tue>
** Slack :chat:auto:
*** only auto
* <2026-12-09 Wed>
** TODO today task
* <2026-12-10 Thu>
** TODO future task
* TODO
** not a day
"""
TODAY = date(2026, 12, 9)


@pytest.fixture
def paths(org_dir):
    (org_dir / "worklog.org").write_text(WORKLOG)
    return Paths(org_dir)


def test_items_drop_auto_and_drawers(paths):
    days = post_worklog.load_days(paths, TODAY)
    assert sorted(days) == [date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 7), date(2026, 12, 9)]  # 12-08 only auto, 12-10 future
    assert [i.text for i in days[date(2026, 12, 4)][1]] == ["🔄 Multi-LOC MR review"]
    texts = [i.text for i in days[date(2026, 12, 7)][1]]
    assert texts == [
        "✅ send projection",
        'see <https://rmt.atlassian.net/browse/DEV-1|DEV-1> &amp; `code` &lt;x&gt;',
        "⬜ review MR _(deadline Wed Dec 9)_",
        "top",
        "nested",
        "Rob 1-1",
    ]
    assert [i.depth for i in days[date(2026, 12, 7)][1]] == [0, 1, 0, 1, 2, 0]


def test_select_days_skips_weekends_gaps_future(paths):
    days = post_worklog.load_days(paths, TODAY)
    assert post_worklog.select_days(days, TODAY) == [date(2026, 12, 7), date(2026, 12, 9)]
    # no entry today: just the previous working day
    assert post_worklog.select_days(days, date(2026, 12, 8)) == [date(2026, 12, 7)]
    # Monday: Friday, not the weekend
    assert post_worklog.select_days(days, date(2026, 12, 7)) == [date(2026, 12, 4), date(2026, 12, 7)]


def test_build_messages(paths):
    msgs = post_worklog.build(paths, TODAY)
    assert msgs[0].startswith("*Worklog · Mon Dec 7*\n• ✅ send projection\n    ◦ see <https://")
    assert "auto item" not in "".join(msgs) and "chat summary" not in "".join(msgs) and "summary bullet" not in "".join(msgs)
    assert msgs[1] == "*Worklog · Wed Dec 9*\n• ⬜ today task"
    assert post_worklog.build(paths, date(2026, 12, 4)) == ["*Worklog · Fri Dec 4 · OOO-Afternoon*\n• 🔄 Multi-LOC MR review"]


def test_previous_day_from_archive(org_dir):
    (org_dir / "worklog.org").write_text("* <2026-12-01 Tue>\n** TODO new month\n")
    (org_dir / "2026" / "2026-11-worklog.org").write_text("* <2026-11-30 Mon>\n** TODO last of nov\n")
    msgs = post_worklog.build(Paths(org_dir), date(2026, 12, 1))
    assert [m.splitlines()[0] for m in msgs] == ["*Worklog · Mon Nov 30*", "*Worklog · Tue Dec 1*"]


def test_chunking():
    blocks = [f"• task {i} " + "x" * 1000 for i in range(8)]
    msgs = post_worklog.messages_for("*T*", blocks)
    assert len(msgs) > 1 and all(len(m) <= post_worklog.CHUNK for m in msgs)
    assert msgs[0].startswith("*T*\n") and msgs[1].startswith("*T (cont.)*\n")
    assert "".join(msgs).count("• task") == 8
    big = post_worklog.messages_for("*T*", ["\n".join(f"• line {i} " + "y" * 200 for i in range(40))])
    assert len(big) > 1 and all(len(m) <= post_worklog.CHUNK for m in big)


class Fake:
    def __init__(self):
        self.sent = []

    def post(self, channel, text):
        self.sent.append((channel, text))


def test_run_posts_once_per_day(paths):
    cfg = SlackConfig(worklog_channel="D9")
    state, c = State.load(paths.state_file), Fake()
    assert post_worklog.run(paths, state, cfg, c, TODAY) == 0
    assert [ch for ch, _ in c.sent] == ["D9", "D9"]
    assert State.load(paths.state_file).last_worklog_post == "2026-12-09"
    assert post_worklog.run(paths, State.load(paths.state_file), cfg, c, TODAY) == 2  # retry the same morning
    assert len(c.sent) == 2
    assert post_worklog.run(paths, State.load(paths.state_file), cfg, c, TODAY, force=True) == 0
    assert len(c.sent) == 4


def test_run_dry_run_and_unconfigured(paths, capsys):
    state, c = State.load(paths.state_file), Fake()
    assert post_worklog.run(paths, state, SlackConfig(worklog_channel="D9"), c, TODAY, dry_run=True) == 0
    assert c.sent == [] and State.load(paths.state_file).last_worklog_post is None
    assert "today task" in capsys.readouterr().out
    assert post_worklog.run(paths, state, SlackConfig(), c, TODAY) == 2


def test_worklog_channel_never_fetched():
    convs = [{"id": "D1", "is_im": True, "user": "U2"}, {"id": "D9", "is_im": True, "user": "U1"}]
    cfg = SlackConfig(worklog_channel="D9")
    assert [c["id"] for c in select_conversations(convs, cfg)] == ["D1"]


def test_config_loads_worklog_channel(tmp_path):
    f = tmp_path / "slack.yaml"
    f.write_text("dms: true\nworklog_channel: D0B3H2HBY77\n")
    assert SlackConfig.load(f).worklog_channel == "D0B3H2HBY77"
