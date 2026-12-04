"""Tests for H1 turn groups. Run: python3 -m unittest discover -s tests (from the skill folder)."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

os.environ["CLAUDE_CODE_SESSION_ID"] = "test-session"
_spec = importlib.util.spec_from_file_location(
    "sessions", Path(__file__).resolve().parent.parent / "scripts" / "sessions.py"
)
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

HEADER = "# Demo\n\n## Overview\n\n*Session in progress...*\n\n---\n\n*Started: 2026-12-04 00:00*\n"


def new_session(d: Path, name: str, content: str = HEADER) -> Path:
    p = d / name
    p.write_text(content)
    return p


class AppendTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.path = new_session(self.dir, "1-demo.md")

    def append(self, prompt, group=None):
        data = {"prompt": prompt, "summary": f"did {prompt}"}
        if group:
            data["group"] = group
        S.append_turn(self.path, data)
        return self.path.read_text()

    def test_group_opens_and_widens(self):
        self.append("a", {"title": "Build it", "summary": "Built the thing."})
        text = self.append("b")
        self.assertIn("---\n\n# Build it (Turns 1–2)\n\nBuilt the thing.\n", text)
        text = self.append("c", {"title": "Ship it", "summary": "Shipped."})
        self.assertIn("# Build it (Turns 1–2)", text)
        self.assertIn("# Ship it (Turn 3)", text)
        self.assertEqual(S.get_turn_count(self.path), 3)

    def test_ungrouped_append_is_unchanged_format(self):
        text = self.append("a")
        self.assertNotRegex(text, r"(?m)^# .*\(Turn")
        self.assertEqual(
            S.parse_groups(text),
            [{"title": None, "summary": "", "turns": [1], "range": "(Turn 1)"}],
        )

    def test_overview_update_with_groups(self):
        self.append("a", {"title": "G", "summary": "s"})
        S.append_turn(self.path, {"prompt": "b", "overview": "New overview."})
        text = self.path.read_text()
        self.assertRegex(text, r"## Overview\n\nNew overview.\n+---")
        self.assertIn("# G (Turns 1–2)", text)


class ParseTests(unittest.TestCase):
    def test_turn_block_does_not_leak_next_group_or_footer(self):
        text = (
            HEADER
            + "\n---\n\n# One (Turn 1)\n\nFirst.\n\n## Turn 1 — 2026-12-04 00:01\n\n### Summary\n\nx\n"
            + "\n---\n\n*Resumed: 2026-12-04 00:05*\n"
            + "\n---\n\n# Two (Turn 2)\n\nSecond.\n\n## Turn 2 — 2026-12-04 00:06\n\n### Summary\n\ny\n"
        )
        turns = S.parse_turns(text)
        self.assertEqual(turns[0]["block"], "### Summary\n\nx")
        self.assertEqual(turns[1]["block"], "### Summary\n\ny")
        groups = S.parse_groups(text)
        self.assertEqual(
            [(g["title"], g["summary"], g["turns"]) for g in groups],
            [("One", "First.", [1]), ("Two", "Second.", [2])],
        )

    def test_session_title_is_not_a_group(self):
        self.assertEqual(S.parse_groups(HEADER), [])

    def test_normalize_fixes_stale_ranges(self):
        text = (
            HEADER + "\n---\n\n# G (Turns 9–9)\n\ns\n\n## Turn 1 — t\n\nx\n\n## Turn 2 — t\n\ny\n"
        )
        self.assertIn("# G (Turns 1–2)", S.normalize_group_ranges(text))


class PromptTests(unittest.TestCase):
    def test_plain_prompt_untouched(self):
        self.assertEqual(S.format_prompt("just do it"), "just do it")

    def test_heading_prompt_fenced(self):
        out = S.format_prompt("# MODEL\nDH4300\n\n# USECASE\npaper trading")
        self.assertTrue(out.startswith("```markdown\n# MODEL"))
        self.assertTrue(out.endswith("\n```"))

    def test_fence_outgrows_inner_fence(self):
        out = S.format_prompt("## Title\n```\ncode\n```")
        self.assertTrue(out.startswith("````markdown\n"))
        self.assertTrue(out.endswith("\n````"))


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def build(self, name, turns):
        p = new_session(self.dir, name)
        for prompt, group in turns:
            data = {"prompt": prompt, "summary": prompt}
            if group:
                data["group"] = {"title": group, "summary": f"{group} summary"}
            S.append_turn(p, data)
        return p

    def test_grouped_source_carries_groups(self):
        self.build("1-tgt.md", [("t1", "Target")])
        self.build("2-src.md", [("s1", "Alpha"), ("s2", None), ("s3", "Beta")])
        _, tgt = S.merge_sessions(self.dir, "2", self.dir, "1")
        text = tgt.read_text()
        self.assertEqual(
            [(g["title"], g["turns"]) for g in S.parse_groups(text)],
            [("Target", [1]), ("Alpha", [2, 3]), ("Beta", [4])],
        )
        self.assertIn("# Alpha (Turns 2–3)\n\nAlpha summary", text)
        self.assertEqual(
            [t["block"].splitlines()[-1] for t in S.parse_turns(text)], ["t1", "s1", "s2", "s3"]
        )

    def test_ungrouped_source_into_grouped_target_gets_own_group(self):
        self.build("1-tgt.md", [("t1", "Target")])
        self.build("2-src.md", [("s1", None), ("s2", None)])
        _, tgt = S.merge_sessions(self.dir, "2", self.dir, "1")
        groups = S.parse_groups(tgt.read_text())
        self.assertEqual(groups[-1]["title"], f"Merged from {self.dir.name}/2-src")
        self.assertEqual(groups[-1]["turns"], [2, 3])

    def test_ungrouped_into_ungrouped_stays_flat(self):
        self.build("1-tgt.md", [("t1", None)])
        self.build("2-src.md", [("s1", None)])
        _, tgt = S.merge_sessions(self.dir, "2", self.dir, "1")
        text = tgt.read_text()
        self.assertNotRegex(text, r"(?m)^# .*\(Turn")
        self.assertEqual(S.get_turn_count(tgt), 2)


if __name__ == "__main__":
    unittest.main()
