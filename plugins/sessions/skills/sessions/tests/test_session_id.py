"""Tests for recovering when CLAUDE_CODE_SESSION_ID changes mid-conversation.

Run: python3 -m unittest discover -s tests (from the skill folder).
"""

import importlib.util
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

os.environ["CLAUDE_CODE_SESSION_ID"] = "test-session"
_spec = importlib.util.spec_from_file_location(
    "sessions_sid", Path(__file__).resolve().parent.parent / "scripts" / "sessions.py"
)
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

HEADER = "# Demo\n\n## Overview\n\n*Session in progress...*\n\n---\n\n*Started: 2026-12-04 00:00*\n"


class SessionIdChangeTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.session = self.dir / "1-demo.md"
        self.session.write_text(HEADER)

    def pending(self, sid: str, data: "dict | str | None" = None) -> Path:
        p = self.dir / S._pending_filename(sid)
        body = (
            data if isinstance(data, str) else json.dumps(data or {"prompt": "p", "summary": "s"})
        )
        p.write_text(body)
        return p

    def orphans(self) -> list:
        return list(self.dir.glob(".orphan-turn-*.json"))

    def test_own_pointer_writes_without_warning(self):
        (self.dir / S._current_session_filename("sid-a")).write_text(str(self.session))
        pending = self.pending("sid-a")
        path, warnings = S.process_pending(self.dir, "sid-a")
        self.assertEqual(path, self.session)
        self.assertEqual(warnings, [])
        self.assertFalse(pending.exists())
        self.assertIn("## Turn 1 — ", self.session.read_text())

    def test_changed_id_adopts_latest_pointer(self):
        other = self.dir / "2-other.md"
        other.write_text(HEADER)
        older = self.dir / S._current_session_filename("old-1")
        older.write_text(str(other))
        past = time.time() - 3600
        os.utime(older, (past, past))
        (self.dir / S._current_session_filename("old-2")).write_text(str(self.session))
        pending = self.pending("new-id")

        path, warnings = S.process_pending(self.dir, "new-id")

        self.assertEqual(path, self.session)
        self.assertEqual(len(warnings), 1)
        self.assertIn("1-demo.md", warnings[0])
        self.assertFalse(pending.exists())
        adopted = self.dir / S._current_session_filename("new-id")
        self.assertEqual(adopted.read_text(), str(self.session))
        self.assertIn("## Turn 1 — ", self.session.read_text())
        self.assertNotIn("## Turn", other.read_text())

    def test_pointer_to_deleted_file_is_skipped(self):
        (self.dir / S._current_session_filename("old")).write_text(str(self.dir / "9-gone.md"))
        self.pending("new-id")
        path, warnings = S.process_pending(self.dir, "new-id")
        self.assertIsNone(path)
        self.assertEqual(len(self.orphans()), 1)
        self.assertIn("no active session", warnings[-1])

    def test_no_session_keeps_turn_as_orphan(self):
        pending = self.pending("lonely", {"prompt": "keep me", "summary": "s"})
        path, warnings = S.process_pending(self.dir, "lonely")
        self.assertIsNone(path)
        self.assertFalse(pending.exists())
        [orphan] = self.orphans()
        self.assertIn("lonely", orphan.name)
        self.assertEqual(json.loads(orphan.read_text())["prompt"], "keep me")
        self.assertIn(str(orphan), warnings[-1])

    def test_unreadable_turn_is_orphaned_not_deleted(self):
        (self.dir / S._current_session_filename("sid")).write_text(str(self.session))
        self.pending("sid", "{not json")
        path, warnings = S.process_pending(self.dir, "sid")
        self.assertIsNone(path)
        [orphan] = self.orphans()
        self.assertEqual(orphan.read_text(), "{not json")
        self.assertIn("failed to write turn", warnings[-1])
        self.assertNotIn("## Turn", self.session.read_text())

    def test_session_end_still_ends(self):
        (self.dir / S._current_session_filename("sid")).write_text(str(self.session))
        self.pending("sid", {"prompt": "bye", "summary": "s", "session_end": True})
        S.process_pending(self.dir, "sid")
        self.assertIn("*Ended: ", self.session.read_text())
        self.assertFalse((self.dir / S._current_session_filename("sid")).exists())


class StopHookTests(unittest.TestCase):
    def test_hook_uses_payload_session_id_for_project(self):
        root = Path(tempfile.mkdtemp())
        proj = root / "proj"
        proj.mkdir()
        session = proj / "1-demo.md"
        session.write_text(HEADER)
        (root / ".current-project-hook-id").write_text("proj")
        (proj / ".current-session-hook-id").write_text(str(session))
        (proj / ".pending-turn-hook-id.json").write_text(
            json.dumps({"prompt": "p", "summary": "s"})
        )

        out = io.StringIO()
        with (
            mock.patch.object(S, "load_config", return_value={"sessions_root": str(root)}),
            mock.patch("sys.stdin", io.StringIO(json.dumps({"session_id": "hook-id"}))),
            redirect_stdout(out),
        ):
            S.run_stop_hook()

        self.assertEqual(json.loads(out.getvalue()), {})
        self.assertIn("## Turn 1 — ", session.read_text())
        self.assertFalse((proj / ".pending-turn-hook-id.json").exists())

    def test_hook_reports_orphan_as_system_message(self):
        root = Path(tempfile.mkdtemp())
        proj = root / "proj"
        proj.mkdir()
        (root / ".current-project-hook-id").write_text("proj")
        (proj / ".pending-turn-hook-id.json").write_text(json.dumps({"prompt": "p"}))

        out = io.StringIO()
        with (
            mock.patch.object(S, "load_config", return_value={"sessions_root": str(root)}),
            mock.patch("sys.stdin", io.StringIO(json.dumps({"session_id": "hook-id"}))),
            redirect_stdout(out),
        ):
            S.run_stop_hook()

        self.assertIn(".orphan-turn-hook-id-", json.loads(out.getvalue())["systemMessage"])
        self.assertEqual(len(list(proj.glob(".orphan-turn-*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
