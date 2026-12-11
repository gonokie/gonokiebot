import json
import unittest
from unittest import mock

import agents
import context
from github import GitHubError

BUDGET = {"full_file_chars": 200, "excerpt_lines": 2, "notes_chars": 100, "skip": ["*.lock", "*.snap"]}

DIFF = (
    "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
    "@@ -10,2 +10,3 @@ def f():\n     a = 1\n+    b = 2\n     return a\n"
    "diff --git a/Cargo.lock b/Cargo.lock\n--- a/Cargo.lock\n+++ b/Cargo.lock\n"
    "@@ -1 +1 @@\n-x\n+y\n"
)


class FakeGitHub:
    def __init__(self, files=None, tree=()):
        self.files = files or {}
        self.tree = list(tree)

    def get_text(self, path, accept, **params):
        if path not in self.files:
            raise GitHubError(404, "Not Found")
        return self.files[path]

    def get(self, path, **params):
        return {"tree": [{"path": p, "type": "blob"} for p in self.tree]}


class SlimDiffTests(unittest.TestCase):
    def test_noise_files_are_named_not_sent(self):
        text, kept = context.slim_diff(DIFF, BUDGET)
        self.assertEqual(kept, ["src/app.py"])
        self.assertNotIn("+y", text)
        self.assertIn("[left out as lockfiles, snapshots or generated code: Cargo.lock]", text)

    def test_changed_ranges_from_hunks(self):
        section = context.split_diff(DIFF)["src/app.py"]
        self.assertEqual(context.changed_ranges(section), [(10, 12)])


class ExcerptTests(unittest.TestCase):
    def test_excerpts_keep_numbered_lines_and_mark_gaps(self):
        text = "\n".join(f"line {n}" for n in range(1, 31))
        out = context.excerpt(text, [(10, 10), (12, 12), (25, 25)], around=2)
        self.assertIn("[lines 1-7 not shown]", out)
        self.assertIn("     8| line 8", out)
        self.assertIn("    14| line 14", out)  # the two nearby changes share one window
        self.assertIn("[lines 15-22 not shown]", out)
        self.assertIn("[lines 28-30 not shown]", out)

    def test_small_files_go_whole_large_ones_as_excerpts(self):
        small = "def f():\n    a = 1\n"
        large = "\n".join(f"x{n} = {n}" for n in range(1, 200))
        gh = FakeGitHub({"/repos/me/app/contents/src/app.py": small})
        self.assertIn("     1| def f():", context.changed_files(gh, "me/app", "abc", DIFF, BUDGET))
        gh = FakeGitHub({"/repos/me/app/contents/src/app.py": large})
        out = context.changed_files(gh, "me/app", "abc", DIFF, BUDGET)
        self.assertIn("[excerpts only: look up me/app:src/app.py for the whole file]", out)
        self.assertNotIn("x100 = 100", out)


class FileListTests(unittest.TestCase):
    def test_lists_neighbours_and_top_level_only(self):
        gh = FakeGitHub(tree=["README.md", "src/app.py", "src/util.py", "src/deep/x.py", "docs/a.md"])
        out = context.file_list(gh, "me/app", "abc", ["src/app.py"])
        self.assertIn("top level: README.md, docs/, src/", out)
        self.assertIn("src/: app.py, util.py", out)
        self.assertNotIn("docs/a.md", out)
        self.assertNotIn("deep/x.py", out)


class UsageTests(unittest.TestCase):
    def test_report_totals_calls(self):
        agents.USAGE.clear()
        agents.record("claude", 1000, 50, 800)
        agents.record("claude", 1200, 70, 1000)
        report = agents.usage_report()
        self.assertIn("total: 2,200 tokens in (1,800 from cache), 120 out", report)
        agents.USAGE.clear()
        self.assertEqual(agents.usage_report(), "")


class ClaudeCodeSessionTests(unittest.TestCase):
    def test_follow_up_resumes_the_session_and_sends_only_the_new_part(self):
        agent = {"provider": "claude-code", "model": "m"}
        reply = mock.Mock(
            stdout=json.dumps({"session_id": "s1", "structured_output": {"a": 1}, "usage": {}}), stderr=""
        )
        agents.SESSIONS.clear()
        with mock.patch.object(agents.subprocess, "run", return_value=reply) as run:
            agents.complete_json(agent, "sys", "opening", {})
            agents.complete_json(agent, "sys", ["opening", "follow-up"], {})
        first, second = run.call_args_list
        self.assertNotIn("--resume", first.args[0])
        self.assertEqual(second.args[0][-2:], ["--resume", "s1"])
        self.assertEqual(second.kwargs["input"], "follow-up")
        agents.SESSIONS.clear()
        agents.USAGE.clear()


if __name__ == "__main__":
    unittest.main()
